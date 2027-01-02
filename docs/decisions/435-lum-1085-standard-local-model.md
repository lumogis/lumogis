# ADR-435: Gemma 4 12B is the standard local model; smaller computers keep the small one, with a warning

**Status:** Finalised
**Created:** 2026-12-22
**Last updated:** 2026-12-25
**Decided by:** Thomas (the model, the requirements, and to install with a warning on smaller computers); design by planning and plan review (claude-opus-5-6), with two reviews by a second model (Claude Sonnet)
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1085
**Supersedes:** ADR 286 (default local chat model)
**Amends:** ADR 241 (the default model of background tasks), ADR 292 (which models a first start downloads)
**Amended by:** ADR 459 (the small model is gone; a computer that cannot run Gemma has no local model)
**Builds on:** ADR 151 (the temporal judge stays on `llama3.2:3b`), ADR 426 (the bundled Ollama version and its limit on earlier chats)

## Context

ADR 286 kept `llama3.2:3b` for a home with 8 GB of memory, and said that the default changes when Thomas raises the minimum. He did, after a test of six models on a computer with 32 GB of memory and a 12 GB NVIDIA card. `gemma4:12b-it-qat` answered 47 of 48 document questions, all 24 relationship questions, all 51 email questions and all 48 speaker commands correctly, and passed 14 of 16 multi-step tasks. `llama3.2:3b` passed none of the multi-step tasks. Gemma took 3.3 seconds for a chat answer.

Gemma does not fit every computer. Core has no access to the graphics card, and Ollama has no API that gives the card's size.

## Decision

1. `config/models.yaml` has two fixed local entries: `gemma-standard` (`gemma4:12b-it-qat`) and `llama` (`llama3.2:3b`). One stored choice (`app_settings.standard_model`) names one of them as the home's standard. There is no list of models by computer size and no name that changes its meaning.
2. **A new home** gets Gemma when Lumogis can use at least 28 GiB of memory (a 32 GB computer), the graphics card file `docker-compose.gpu.yml` is switched on, and the bundled Ollama is used. Otherwise it gets the small model, and everyone sees that its answers will often be wrong and that speakers and multi-step tasks are off. The installation is never refused. Until the first account exists, each start decides again.
3. **An existing home keeps its model.** An update downloads nothing and switches nothing. An admin finds an offer under **Settings → AI models**. If the choice can't be read, the small model is used and nothing is written.
4. Background tasks, Auto, the privacy fallback and speakers follow the standard. New chats, Auto and speakers follow another local default if the household has set one. The temporal judge stays on `llama3.2:3b` (ADR 151).
5. A saved chat whose model is missing moves to a local model or to Auto, never to an online default. An online model never takes the plain name of a local one.
6. Thinking is off for Gemma, and a caller can set it per request. The test showed no gain from thinking in the models that were measured both ways.
7. When Ollama can't read a tool call the model wrote (`expected 'call:' prefix` and similar), the request is sent once more, unless text has already reached the reader. The circuit breaker counts it as one call.
8. The graphics card file is part of each release. It leaves 1,536 MB of the card free (`LLAMA_ARG_FIT_TARGET`) for the search model and the part that reads photos, and it tells Core that a card is switched on. It gives Core no device.
9. The documentation says: recommended are 32 GB of memory and an NVIDIA card with 12 GB. A card with 8 GB should be enough; that is calculated, not tested.

## Alternatives considered

- **A list of models by computer size, with one moving name:** more combinations than a household product can test, and the moving name lost the mark that tells local from online.
- **Refuse to install on a smaller computer:** Thomas chose the warning.
- **Switch existing homes with the update:** a 7 GB download nobody asked for, and it would change a household's choice.
- **Read the card's size with a privileged helper:** more access to the computer for one number. The AI models page looks at how much of the model is on the card after it has loaded, and says so when it is too little.

## Consequences

- On a computer that fits, good answers, speakers and multi-step tasks work from the first day.
- The full product now needs 32 GB and an NVIDIA card, and the user has to switch on the card file before the first start. Who switches it on later has to choose Gemma in the settings.
- A home that had downloaded `gemma4:12b-it-qat` itself sees it under the name Gemma 4 12B; saved chats keep working.
- The limit on earlier chats (ADR 426) must stay in the shipped compose file. Without it Ollama can fill several more gigabytes of memory.
- The finished build ran with the real model on a 12 GB card on 2026-12-26: a new install chose Gemma by itself, and chat, files, photos, questions over several files and speaker commands worked. A German question over files came back empty, and speakers refused both temperature questions. The run led to three repairs: an empty final answer is asked for once more, the model is loaded once after each start (the first answer had taken 99 seconds), and a room's name no longer makes a sensor personal at a speaker.

## Revisit when

- a clearly better model of the same size appears (it becomes a third fixed entry),
- Ollama reports the size of the card,
- there are results from a real 8 GB card, or from AMD cards.
