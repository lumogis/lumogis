# ADR-459: One local model, Gemma 4 12B, or none; the small model is gone

**Status:** Accepted
**Created:** 2026-12-28
**Last updated:** 2026-12-29
**Decided by:** Thomas (2026-12-28: the small model goes completely, with no notice period and no rules for older homes, and the release notes say what to do); design by planning and plan review (claude-opus-5-6), with reviews by Claude Sonnet and ChatGPT
**Linear:** LUM-1224
**Supersedes:** nothing as a whole
**Amends:** ADR 435 (the small model on smaller and existing computers), ADR 286 (already superseded by 435; its model is now gone), ADR 151 (the reference judge), ADR 241 (the default model of background tasks)

## Context

ADR 435 made Gemma 4 12B the standard model and kept `llama3.2:3b` for computers that cannot run it, with a warning. Its answers were often wrong and it passed none of the multi-step tasks in the test. Keeping it meant two sets of behaviour, downloads and texts for a model the project does not want to answer for.

## Decision

1. `config/models.yaml` has one fixed local entry, `gemma-standard`. The stored choice `app_settings.standard_model` names it or nothing. The `llama` entry and the download of `llama3.2:3b` are removed.
2. A computer that cannot run Gemma gets no chat model. It is still installed. Documents and search work. The setup page and the Windows setup say why in words.
3. **Auto without a local model** answers online only when the member may go online and an online model is usable, and only when it is certain that no local model exists. Looked-up pieces that stay at home are left out before the request is built. Passages from ordinary documents and the member's saved facts (ADR 457) can go, as with any online answer. A saved chat that holds such a piece, or an answer written at home, is refused and not sent. If Ollama does not answer, the answer is an error, never an online one, unless the member presses **Ask online**. Privacy still starts at **Local only**, and no update moves a home online.
4. **Background work without Gemma** uses the household's own default model when that is a model on the computer, for tasks that change nothing. Otherwise the task is skipped. No task takes a downloaded model by itself. Speakers never go online.
5. **The temporal judge** pin moves from `llama3.2:3b` to `gemma4:12b-it-qat` (amends ADR 151). As before it is a deployment pin, not a measured pass: the eval has not been run on it, and auto-apply stays off by default. Without the model the judge does not run, and the episode is handled once a model exists.
6. No notice period and no rules for older homes. A downloaded `llama3.2:3b` stays on the disk as an ordinary model that nothing takes by itself, the chat page included; a person can pick it, make it the household's default or delete it. An `.env` that names it keeps downloading it. The release notes say what to do.
7. The release checks run without a graphics card. The install check is the home without a model (left out when a published 0.18.x is rehearsed). Checks that need an answer use a stand-in for Gemma that is never part of a release file. Before each release from the version after 0.18.1, one run with the real Gemma is made on a computer with a graphics card.

## Alternatives considered

- **Keep the small model with its warning (ADR 435):** Thomas chose to remove it.
- **A notice period, or keep it for existing homes:** two behaviours to maintain and test for longer; Thomas chose neither.
- **Choose another downloaded model by itself:** an unmeasured model would answer without anyone having chosen it.
- **Send Auto online with everything when there is no local model:** breaks the rule that what stays at home stays at home.

## Consequences

- A home on the small model needs 32 GB of memory and an NVIDIA graphics card for Gemma, or an online AI key with online AI allowed, or a model it adds and makes the default. Its chats and documents stay.
- The first download without Gemma is about 2 GB smaller (worked out, not measured).
- Documents read while there was no model get no names when Gemma arrives later; reading them again does it.
- A home whose `OLLAMA_URL` points outside the house and which allows online AI can now get online answers from Auto.
- An application that names the model `llama`, or `gemma-standard` where it is not the standard, is refused for anything that needs a model. Reminders, list commands and price checks still work.
- Still not tested: a card with 8 GB (calculated only) and Macs.

## Revisit when

- a smaller model passes the measured tests of ADR 435,
- there are results from a real 8 GB card, AMD cards or a Mac,
- the temporal judge eval is run on Gemma.
