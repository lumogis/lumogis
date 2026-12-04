# ADR-292: A first run a household can finish: Core downloads the models, the first page shows it
**Status:** Finalised
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1009); finalised by /verify-plan --headless
**Linear:** [LUM-1009](https://linear.app/lumogis/issue/LUM-1009/a-first-run-a-household-can-finish-download-progress-a-plain-tour-a)
**Builds on:** ADR 277 (Core installs a model after start), ADR 273 (first-admin setup), ADR 221 (one write in the tour), ADR 289 (help pages link to the docs)
**Plan:** `.cursor/plans/LUM-1009-first-run-a-household-can-finish.plan.md`
**Exploration:** `.cursor/explorations/LUM-1009-first_run.md`
**Draft mirror:** `.cursor/adrs/LUM-1009-first_run.md`

## Context

LUM-1009 (theme *Solid and simple*, demo steps 1–2) asks for a first run a newcomer can finish alone: download progress on the first page, a short plain tour, starter questions in an empty first chat, a Help entry on every page, a plain-words setup address error and a member tour without hedges.

Two code facts shape the decision:

- The orchestrator entrypoint (`orchestrator/docker-entrypoint.sh:300-365`) downloads the embedding and chat models **before** it starts the API, and Caddy waits for the orchestrator to be healthy. During the first model download (about 2.3 GB with `llama3.2:3b`, ADR 286) no Lumogis page exists. On a slow line the download also outlasts the 300 s health start period, so `docker compose up -d` probably stops with "dependency failed to start" (inferred, to be proven in Pass 0).
- Ollama has no endpoint that lists downloads in progress. A pull's progress is visible only to whoever holds a `/api/pull` stream. A second pull of the same blob joins the first, and a download is cancelled when its last waiter leaves and resumes from part files later (`server/download.go`, v0.20.3).

Core already has the pieces: streamed pull progress (`ollama_client.iter_pull_progress`, LUM-449), post-pull finalisation and embedding readiness, and the "Core installs the model after start" pattern for the speech model (`services/stt_model_readiness.py`, ADR 277). Privacy mode defaults to `local_only`.

## Decision

**Core owns the first-start model download.** The entrypoint keeps only the wait for Ollama. After the API is up, a background service (`services/ollama_model_install.py`, the ADR 277 shape: module state under one lock, no HTTP under it, a start-up kick plus a retry job) downloads `EMBEDDING_MODEL` and then each `OLLAMA_EXTRA_MODELS` entry with streamed progress, then activates embeddings. The public `GET /api/v1/setup/status` gains an additive `models` block with a state, one item per role (`search`, `chat`; no model names), bytes done and total, and a rounded time left. The setup page, an app-wide notice and the tour's last step show it. The tour becomes one step list: what Lumogis does, add a first document (upload, with sources "later in Settings"), local or online AI (explained, **no setting written**; an optional handoff to AI services), and done. The member flow starts with the household step, without hedges. An empty chat always shows starter questions: general ones until entities are ready, then the existing guided ones. This amends Decision 8 of the LUM-993 plan ("library card **or** chips" becomes "chips always, plus the library card when the library is empty"); ADR 247 and ADR 279 do not record that rule, and ADR 247's rejection of hiding the chips on an empty library still holds. While the chat model downloads, chat stays usable (a household may use an online AI); the empty region shows the download line and a failed send says the chat model is still downloading. Every page's (i) links to its docs page through `docUrl()` (ADR 289), Chat home, document chat and entity detail get an (i), and the account menu and phone More sheet get a Help item that opens `HELP_START_URL`. Jobs that need the local models are **held at claim**, not failed: `register_batch_handler(..., ready=)` lets a kind declare a readiness check, and the queue does not claim held kinds (ingest upload, watched file, folder scan, entity extraction, session summary, chat summary). Held jobs spend no attempt and write nothing; other kinds drain as before. The hold lasts while the install is checking, waiting for Ollama or downloading, and for up to two hours after a failure (a network blip is retried inside that window); then jobs run as before. Core primes the install state before its scheduler starts, so a job left pending by a restart is never claimed in the moments before the install starts. A first-run Playwright walk runs in LUM-1011's fresh-install job without asserting server-computed readiness.

## Alternatives Considered

See `.cursor/explorations/LUM-1009-first_run.md` for detail.

- **Entrypoint pulls in the background, Core joins the pull to read progress.** It works through Ollama's join-by-digest, but it leaves two owners of one model list, one of them an orphaned shell process, and Core's join starts a download anyway when none is running.
- **A static "Lumogis is starting" page from Caddy.** It has no figures, and the setup page stays unreachable. It is not needed once Core binds in seconds.
- **Reading Ollama's part files from a shared volume.** That depends on an internal file format and still doesn't start the API earlier.
- **The admin starts the download from the UI.** It adds a step and a choice to first run, which ADR 286 decided against.
- **Choosing the privacy mode inside the tour.** It is a second write in a modal designed for one (ADR 221). ADR 227 already explains privacy mode where a cloud model is blocked.
- **A Help drawer with bundled docs.** ADR 289 and the 2026-11-21 decision chose short in-app help that links to the docs.

## Consequences

- **Easier:** `docker compose up -d` returns as soon as the databases and Core are up, so "create the admin account straight after `up -d`" (quickstart, ADR 273) is possible during the download. The likely slow-line `up -d` failure goes away. Both default model downloads (Ollama and the speech model) follow one pattern.
- **Harder:** "healthy" no longer means "the models are present". Test stacks and scripts that need a real model must wait for `setup/status` `models.state == ready`. Pass 1 inventories them. The orchestrator health `start_period` stays 300 s (Docker marks a container healthy at its first passing check, so shrinking gains nothing); its comment says healthy no longer means models present. The batch queue gains a generic hold: any future kind that calls a local model registers the same readiness check.
- **Public surface:** `setup/status` (already public, no-store, database-free) reports roles and bytes, never model names. No new auth-bypass prefix.
- **Future chunks:** LUM-988 adds its phone step as one entry in the tour's step list. LUM-1016 sweeps the new copy and keeps the docs link in `PageHeader`. A restart mid-download is cancelled by Ollama and resumes from part files on the next start. The admin LUM-449 pull refuses while the start-up download runs.

## Revisit conditions

- Ollama adds an endpoint that lists downloads in progress → reconsider observing instead of owning.
- The gap between `docker compose up -d` and Core binding grows past about 30 s (for example a long migration) → add the Caddy static "starting" page.
- Core is allowed more than one worker process (LUM-832 lifted) → module state must move to Postgres (as LUM-449 jobs are).
- A tour step needs to write a setting (privacy mode, personal instructions) → a new ADR amending ADR 221 and ADR 227.
- The Release adds a model larger than about 5 GB by default → re-check the time-left wording and the quickstart download figures.

## Implementation notes (as built)

- **Service:** `orchestrator/services/ollama_model_install.py`. Internal start state `idle`; `prime()` sets `checking` before `scheduler.start()`; `start()` registers a 30 s retry job and kicks the first pass; `abandon()` returns to `idle` if `start()` raises. Items run search first; a failed item does not stop the pass; a stream with no byte change for 300 s (or a read timeout of 300 s) fails and is retried with backoff 30·2^(n-1) s capped at 900 s (at least 60 s after a failure). An Ollama error line containing "no space left on device" gives `reason: "disk_full"`, anything else `"other"`; the error text stays in the operator log. Ollama answering 400 to `/api/show` counts as a failed download, other non-200/404 answers as "waiting for Ollama".
- **Config:** `config.get_ollama_startup_models()`, `config.ollama_skip_wait()`, `DEFAULT_EMBEDDING_MODEL`, `DEFAULT_OLLAMA_EXTRA_MODELS`. `OLLAMA_EXTRA_MODELS` unset means `llama3.2:3b`, empty means none; `OLLAMA_SKIP_WAIT=true` means no download and `models: null`. No new environment variable.
- **Public contract:** `SetupStatus.models` (`ModelDownloadStatus`: `state`, `items[]` of `{role, state, bytes_done, bytes_total}`, `seconds_left`, `reason`). Additive in OpenAPI; never a model name, digest or error text. Accepted residual: during a download, `bytes_total` and the rate can hint at a custom model's size and the line speed to anyone who can reach the setup page.
- **Batch queue:** `register_batch_handler(kind, payload_model, *, ready=None)`; `held_kinds()` / `kind_is_held()`; `_CLAIM_SQL` binds the held list as `%s::text[]`. Held: `ingest_upload`, `ingest_watch_file`, `ingest_folder`, `entities_extract`, `session_end`, `chat_summary`. A `ready` check that raises counts as ready (logged once per kind). `jobs_may_run()` is False while the install is in progress or failed, and True once 2 h have passed since the first failure of a streak, whatever the retry is doing.
- **Other Core:** the admin async pull answers 409 while the start-up download runs (`ollama_pull_jobs.assert_no_running_job`); `embedding_readiness.try_activate_embedding` is serialised by a lock; the first library scan waits for every start-up model (`main._embedding_readiness_retry_tick`). The entrypoint keeps only the Ollama wait inside the `OLLAMA_SKIP_WAIT` guard. The healthcheck `start_period` stays 300 s.
- **Web:** `api/setup.ts` `getModelDownload`, `features/setup/useModelDownload.ts`, `copy/modelDownload.ts` (variant × state table), `features/setup/ModelDownloadStatus.tsx` (setup card, shell banner, one line on the Done step and in an empty chat; failed shown to admins only after sign-in). Tour: `features/onboarding/tourSteps.tsx` + `TourStepBodies.tsx`; handoffs to `/documents` and `/settings/ai-services`; arrival focus in `useOnboardingArrivalFocus.ts`. Starters: `copy/starters.ts`, `features/wow/guidedPrompts.ts`; chat failure copy during the download through `chatFailureCopy`. Help: `copy/helpDocs.ts` `pageDocs`; `PageHeader.docs` is required; Help in the account menu and the More sheet. On a phone with no More sheet (Settings is the fifth tab) Help is reached through each page's (i).
- **Not proven at finalisation:** the slow-line `docker compose up -d` failure (Pass 0: no `tc` on the host), a cold real-model download on a household line, and the Playwright first-run walk against a live stack (it runs in the `web-e2e.yml` fresh job on the next `dev` push). A local run with a scripted fake Ollama showed the first `200` from `setup/status` 2 s after start and a queued upload held at attempt 0 until the models were ready.

## Status history
- 2026-11-24: Draft created by /explore --headless (LUM-1009)
- 2026-11-24: Revised during /review-plan --arbitrate R1 — the starter-chips change amends LUM-993 plan Decision 8, not ADR 247 D4 (mis-cited); "Audit gets an (i)" corrected to entity detail (no Audit route); `start_period` kept at 300 s; added the claim-time hold of model-dependent batch kinds, the two-hour hold after a failed download, boot priming, and chat behaviour during the download.
- 2026-11-24: Finalised by /verify-plan --headless — implementation confirmed the decision; implementation notes added. Two details refined during implementation: a 400 from Ollama's `/api/show` counts as a failed download (not "waiting"), and the two-hour release applies in every install state once the window has passed.
