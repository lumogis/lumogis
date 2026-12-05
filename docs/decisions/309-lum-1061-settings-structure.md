# ADR-309: Settings a household can understand — five groups, one AI models page, only what is set up
**Status:** Finalised
**Created:** 2026-12-04
**Last updated:** 2026-12-04
**Decided by:** /explore LUM-1045, guided session with Thomas (Claude Opus); plan decisions P1–P5 confirmed by Thomas 2026-12-04
**Finalised by:** /verify-plan --headless 2026-12-04 (claude-opus-5-5)
**Linear:** [LUM-1061](https://linear.app/lumogis/issue/LUM-1061/settings-slice-1-the-new-structure-one-ai-models-page-and-only-what-is) (implementation); [LUM-1045](https://linear.app/lumogis/issue/LUM-1045) (exploration)
**Plan:** `.cursor/plans/LUM-1061-settings-slice-1-structure-models-page.plan.md`
**Exploration:** `.cursor/explorations/LUM-1045-settings_structure.md`
**Draft mirror:** `.cursor/adrs/settings_structure.md`
**Builds on:** [ADR 279](279-lum-993-web-design-system.md) (one Settings list, `settingsNav.ts`)

## Context
Settings had 25 pages for an admin (18 for a member) in six groups, showed Email pages without a mailbox, and spread AI models over three pages with no household default (Thomas, 2026-11-26). LUM-1048 lays out the Settings look and needs a fixed structure. The plugin boundary work that would let optional parts be switched off on the server (LUM-462) is paused. Research (ChatGPT, Claude, LM Studio, Jan, Msty, Open WebUI, Home Assistant, Synology, Nextcloud; hide-vs-disable guidance) is in the exploration.

## Decision
Settings has five groups: **You · AI models · Privacy and data · Apps · Household** (admin). Developer pages stay behind the developer switch as before.

**One AI models page** holds:
- the household default ("New chats start with"). There is no per-member default; members still pick a model in each chat.
- local models with their size, the memory they need, and a Fits / Tight / Too big badge.
- for admins, Add (hand-kept suggestions plus "Other") and Remove.
- answer ratings for each model.
- the online/local choice, with keys shown only when online AI is allowed.
- better search ranking.

**Each optional part is one Apps row**, shown when it is set up. An "Add …" row appears only when this person could set the part up, and what a person can never change is hidden. Members see a read-only Knowledge graph page when the graph is on.

The admin **Apps page** shows an honest status for each part. It offers a real on/off **only where the server can do it**, which today means the knowledge graph. There is no off switch that only hides a menu entry.

Data check becomes a section of Health and backups. Email's three pages become one page with sections. Every old address redirects, to the right section where there is one.

### As implemented (LUM-1061)
- **Household default** = the stored `app_settings.default_model` when it is a *configured* model; else the first model enabled with no user, then the first configured model. One rule: `orchestrator/services/default_model.py::household_default_model`. `services/admin_ollama.py` and legacy `GET /settings` both call it.
  - Whether a person can use the default is decided per person: AI keys belong to each person under sign-in, and each person has a privacy choice. The client applies it with `features/chat/startModel.ts::pickStartModel`.
  - `GET /api/v1/models` returns `default_model_id` without the fallback (`fallback=False`).
  - Admins write it with `PUT /api/v1/admin/models/default` (admin + same origin, audited as `household_default_model.changed`).
  - Removing the model behind the default clears it, with an audit row giving reason `model_removed`.
- **Fit badge** (`services/admin_ollama.py::model_fit`), calibrated to LUM-1008's measured load figures:
  - memory needed ≈ file size + 1 GiB;
  - budget = this computer's total memory − 4 GiB;
  - **Fits** at ≤ 80 % of the budget, **Tight** at ≤ the budget, otherwise **Too big**.
- **Suggestions:** four hand-kept models (`SUGGESTED_MODELS`), facts only, never "recommended".
- **What is set up:** `GET /api/v1/me/shell` gains `feeds_on` and `paperless_on`, beside `email_connected` and `knowledge_graph_on`. `settingsNav.ts` entries declare `requires` (a shell flag) and, where the person could set the part up, an `addLabel`.
  - While the shell state is loading, optional rows stay hidden.
  - If the shell read fails, rows that have an `addLabel` show under their plain title.
- **Apps status:** `GET /api/v1/admin/apps` returns counts only, never user ids. The knowledge graph status comes from the Knowledge graph page's own state, so the two pages never disagree.
- **No Folders row:** no Web page manages folders; that work stays with the "manage folders from the Library" Later item.
- **Row counts:**
  - admin: 20 rows with every optional part off, 22 with all on;
  - member: 15 with nothing set up, 16 with a mailbox and the graph on.

## Alternatives Considered
- **Keep six groups and only hide pages that are not set up:** this leaves the three-page models problem.
- **Real on/off for every optional part now:** needs LUM-462's plugin boundary. It becomes the later step on the same Apps page.
- **Open WebUI's model (admin and personal defaults, full catalog):** this is the "overwhelming" pattern.
- **A household default that must be usable by everyone:** rejected during planning. Under sign-in an online model has no key "for no user", so an online default would never be returned.
- **The exploration's fit thresholds (1.2 × / 60 % / 85 %):** rejected. They would call the 8B model "Tight" on an 8 GB machine where Ollama refuses to load it.

## Consequences
- **Easier:**
  - Settings reads `GET /api/v1/me/shell` for what is set up.
  - The chat reads the household default from `GET /api/v1/models` (`default_model_id`).
  - `pickStartModel` is the one client place that applies the default.
- **Easier:** LUM-462's later switches have a home (`AdminAppsResponse.parts`; keep `AppPartId` stable), and so does LUM-878's "Auto" (a value of the household default).
- **Harder:**
  - There is no per-member default model; adding one later needs a new decision.
  - A household default can be a model that some members cannot use. They start on their first usable model, and the AI models page tells them.
- **Known limit:** the fit badge measures the memory of the computer Core runs on. A household whose Ollama runs on another computer gets badges for the wrong machine, and GPU memory is not counted. Both are recorded in the code at `model_fit` and in the Later items.
- **Behaviour change:** in legacy `GET /settings` and in discovery's `default_model`, a stored online default under sign-in is now returned rather than replaced by the first enabled model.
- **Future chunks:**
  - New Settings pages declare `requires` and, if a person can set the part up, an `addLabel`.
  - A model with a memory cost belongs on the AI models page.
  - Group ids are `you | models | data | apps | household | developers`.

## Revisit conditions
- **LUM-1008's measurement runs:** the AI models page may then mark a model "recommended".
- **LUM-462 moves Email behind the plugin boundary:** Apps then gets real off switches for Email and the other plugins.
- **A GPU-backed install, or Ollama on another computer, becomes common:** the fit badge then needs the right machine's memory.
- **Members ask for their own default model in real use** (more than one household reports it).

## Status history
- 2026-12-04: Draft created by /explore (decisions D1–D5 agreed with Thomas)
- 2026-12-04: Finalised by /verify-plan — implementation confirmed the decision. These details came from the plan and were confirmed by Thomas (P1–P5): the household default is "configured" and usability is decided per person; the fit numbers were calibrated to LUM-1008; there is no Folders row; `/admin/apps` is a counts-only read. Evidence: `services/default_model.py`, `routes/admin_models.py`, `services/admin_apps.py`, `features/settings/settingsNav.ts`, `features/models/*`; tests listed in the plan's Implementation Log.
