# Capabilities

> Lumogis is a self-hosted household AI platform: Core indexes and retrieves your material locally, applies policy-gated tools and actions, and optionally calls configured cloud models with composed prompts and retrieved excerpts—not a bulk upload of your archive.

## Contents

- [Core Platform](#core-platform)
- [Knowledge Graph](#knowledge-graph)
- [Memory & Entities](#memory--entities)
- [Notes & Voice](#notes--voice)
- [Lumogis Web](#lumogis-web)
- [Search & Retrieval](#search--retrieval)
- [Auth / Users / Credentials](#auth--users--credentials)
- [MCP & Tool Catalog](#mcp--tool-catalog)
- [Mobile / Offline / Fallback](#mobile--offline--fallback)
- [Capabilities / Plugins](#capabilities--plugins)
- [Agentic Delivery](#agentic-delivery)
- [Deployment](#deployment)

---

## Core Platform

Core is the FastAPI orchestrator: HTTP APIs, business logic, optional in-process plugins, signals, actions, Postgres metadata, Qdrant vectors, and optional out-of-process capability services behind the same deployment story.

- Default Compose runs Core with Postgres, Qdrant, Ollama, Lumogis Web, Caddy (same-origin routing to the SPA and Core APIs), and stack-control.
- Ingestion and indexing pipeline feed semantic search; sessions and related metadata live in Postgres.
- **Postgres connection pooling:** Core uses an in-process `ThreadedConnectionPool` behind the unchanged `MetadataStore` port (`LUMOGIS_PG_POOL_MIN` / `LUMOGIS_PG_POOL_MAX`, default 2/10) so concurrent routes and scheduler jobs no longer share one connection — see **[ADR 210](decisions/210-lum-816-db-connection-pooling.md)**.
- **Filesystem inbox auto-ingest:** drop supported files into **`ai-workspace/inbox/`** (container path **`/workspace/inbox`**); configurable **`LUMOGIS_INBOX_*`** modes (**`event`**, **`poll`**, **`off`**), write-stability before ingest, a regular look through the folder so that nothing is missed, and **`ai-workspace/quarantine/`** for files that keep failing. See **[ADR 070](decisions/070-lum-330-folder-watch-inbox.md)** and **`docs/LUMOGIS_REFERENCE_MANUAL.md`**.
- **Family folder:** an admin can name one library folder whose files are shared with every member who has Family access; new, changed, renamed and deleted files are followed, and subfolders can be kept to the admin who marks them. It is set through **`/api/v1/admin/family-folder`**. Uploads and notes can be sent to Family with `destination: family`.
- **Jupyter notebooks:** `.ipynb` files are read cell by cell (text and code, without outputs).
- **Ingest job progress:** uploads and batch jobs expose per-stage progress (extract → chunk → embed → graph) via poll endpoints and SSE on **`/events`**; the Library upload panel shows multi-file batch status.
- **Page-aware document reading:** Word tables are kept row by row in reading order, and Word headings and lists as structure; a PDF is read page by page, with OCR only for pages that have little or no text. Each stored piece remembers its page and heading path, pieces never cut a table row or list item in half, and chat sources show the page ("· p. 3"). Documents added before this reading keep the old one until they are read again (**Read again** in the Library, or an admin **Rescan**).
- **Multi-path ingest compose binds:** admin **`PUT /settings`** can list multiple **`ingest_paths`**; indices **1..n** use **`orchestrator/compose_ingest_binds.py`** to generate tiered **`docker-compose.override.yml`** snippets (stack restart still required) — see **[ADR 072-lum-401](decisions/072-lum-401-compose-multibind-generator.md)** (ADR number collides with client-only overlay — see **`docs/decisions/`** index).
- **Signals** ingest external or scheduled inputs (feeds, pages, calendars, email, and similar); monitors poll, score, and persist for downstream use.
- **RSS / web-page outbound policy:** feed and page adapters route every outbound fetch through **`services/outbound_signal_fetch.py`**, reusing the connector URL validator and validating each redirect hop — see **[ADR 216](decisions/216-lum-838-rss-page-outbound-policy.md)**.
- **Source edit and poll health:** **`PATCH /api/v1/sources/{id}`** edits `name`, `category`, and `poll_interval` for every `source_type`; all pollers record `last_poll_error_code`; deleting any source type unschedules its poll job — see **[ADR 215](decisions/215-lum-837-source-edit-and-health.md)**.
- **Per-user source creation:** **`POST /api/v1/sources`** is owner-scoped like sibling routes so household members add their own paperless, RSS, and page sources — see **[ADR 217](decisions/217-lum-839-per-user-source-creation.md)**.
- **Email (IMAP) signal source:** read-only mailbox polling via `feed_monitor` (`source_type="imap"`) with on-box importance/category classification (local model only on mail body); multi-mailbox per user via instance-scoped connector credentials — see **[ADR 174](decisions/174-email-imap-signal-source.md)** and **`docs/LUMOGIS_REFERENCE_MANUAL.md`**.
- **Email (IMAP) egress containment (optional):** IMAP egress is constrained to the declared mailbox host by two honest layers — an in-process allowlist that runs on every deployment (`LUMOGIS_FF_IMAP_EGRESS_GUARD`; in-process, so defense-in-depth, not an external wall) and, on Docker, a Squid `CONNECT`-tunnel proxy (`LUMOGIS_IMAP_EGRESS_PROXY`) that allowlists mail hosts by SNI and refuses undeclared hosts at the network layer — see **[ADR 178](decisions/178-lum-625-email-imap-egress-containment.md)**.
- **Email categories and labels:** every mail is in one of **People**, **Admin**, **Updates** or **Offers**, with labels inside them; per-user editable names, hints, own labels and categories, and stored rules — see **[ADR 175](decisions/175-email-user-editable-taxonomy.md)**.
- **Moving mail and Recently sorted:** a mail, or several, can be moved to another category or label; Lumogis then offers the same for future and older mail from that sender or company, only after a yes. **Recently sorted** lists what was sorted in the last 30 days, also without asking, with **Undo** for what Lumogis changed. A move made in the user's own mail app is noticed and listed too, without **Undo**, because Lumogis changed nothing in the mailbox.
- **Labels and rules in your own words, suggested labels:** a member types or says what should go where, in English or German; the on-box model turns it into a list to check, and nothing is saved before **Save**. Lumogis suggests labels for unsorted mail on a common topic and for companies that write a lot; a mail never makes a label or rule by itself. See **[ADR 406](decisions/406-lum-1145-own-words-and-suggestions.md)**.
- **IMAP label write-back:** optional act-tier sync of Lumogis classification to mailbox folders/flags, with one choice per category to file without asking and a question before an existing folder is used — see **[ADR 176](decisions/176-email-imap-writeback.md)** and **[ADR 183](decisions/183-email-label-write-back.md)**.
- **IMAP poll cursor safety (ADR 177):** cursor advances only after successful processing so transient failures do not skip messages.
- **Mailbox poll health:** `sources.last_poll_error_code` is stamped at every IMAP connect (not construction) with a four-code taxonomy (`credential`, `egress_blocked`, `network`, `config`) so Email signals surfaces self-healing failure banners — see **[ADR 195](decisions/195-lum-633-poll-health-connect-phase.md)**.
- **OAuth refresh failure kinds:** `OAuthRefreshError` carries the same four-code `kind` at the raise site so token-endpoint timeouts, revoked grants, and missing operator client ids no longer all read as `credential` in the health banner and send path — see **[ADR 196](decisions/196-lum-757-oauth-refresh-failure-kinds.md)**; a transient failure now backs off per mailbox honouring `Retry-After` — see **[ADR 228](decisions/228-lum-761-oauth-refresh-transient-retry.md)**.
- **SMTP send opt-in error mapping:** `PUT /me/email-sources/{id}/smtp` maps `load_connection` failures to distinct HTTP status codes (`imap_not_configured`, `imap_reauth_required`, `mailbox_unreachable`, `egress_blocked`, `oauth_unavailable`, and related) instead of a blanket `422 imap_not_configured`; the setup form surfaces a non-blocking notice — see **[ADR 197](decisions/197-lum-759-smtp-optin-error-mapping.md)**.
- **Post-setup send enablement:** mailbox cards expose Sending as a named control after setup (not only during create); OAuth mailboxes enable without a password prompt — see **[ADR 198](decisions/198-lum-769-send-capability-surface.md)**.
- **Plaintext mailbox-host enumeration:** egress allowlists read `(host, port)` from `sources.url` instead of decrypting credential payloads on every enumeration — see **[ADR 199](decisions/199-lum-634-plaintext-mailbox-host-enumeration.md)**.
- **Mailbox IMAP host invariant:** `PUT /me/connector-credentials/imap?instance={source_id}` rejects credential `host`/`port` that do not match the owned `sources.url` (`422 imap_host_mismatch`) — see **[ADR 200](decisions/200-lum-773-mailbox-host-invariant.md)**.
- **Email search:** stores extracted message text at ingest and searches sender, subject, and body locally via **`GET /api/v1/email/search`** with per-field match counts; numeric prefix search; thread quote deduplication — see **[ADR 211](decisions/211-lum-819-email-search.md)** and **`docs/LUMOGIS_REFERENCE_MANUAL.md`** §Email.
- **Process-wide egress ceiling:** boot-baked in-process outbound allowlist complementing per-connector guards — see **[ADR 179](decisions/179-lum-571-process-wide-egress-ceiling.md)**.
- **SMTP send:** household members send mail as themselves via configured SMTP credentials with Ask/Do approvals — see **[ADR 185](decisions/185-smtp-send.md)**.
- **Proactive email surfacing:** snooze re-surface, morning brief, and needs-you push — see **[ADR 180](decisions/180-proactive-email-surfacing.md)**.
- **Routines** automate trusted **Ask** toward **Do** after repeated clean approvals (threshold from configuration).
- Notifications route through an **in-process dispatcher** with per-user **routing preferences** (Postgres-backed), **ntfy**, **Web Push**, and **in-app SSE** channel adapters; daily digest and connector-backed paths remain. Household operators edit the per-type × per-channel matrix in **Lumogis Web → Me → Notifications** — see **[ADR 077](decisions/077-lum-189-notification-architecture.md)** and **[ADR 098](decisions/098-lum-93-notification-settings-ui.md)**.
- Server-sent events are available at **`/events`** for live streams.
- Legacy OpenAI-style **`/v1/*`** routes remain for compatible clients (for example optional LibreChat); Lumogis Web uses the versioned **`/api/v1/*`** façade.

- **Ask about your home (optional):** an admin connects Home Assistant, and Frigate if there is one, in **Settings → Apps → Home Assistant**. Chat can then answer "what happened overnight?" and "is the garage open?" from the Home Assistant log, the current state of the doors, locks and alarm, and the cameras' detections, summarised by Lumogis to fit a small local model. In chat it only reads and keeps no copy of what it reads. At a Home Assistant voice speaker (with Lumogis's own Home Assistant component) it can also operate ordinary devices by voice through one checked path: never locks, alarms, garages or gates, and a command that came after Lumogis read the house waits for an admin's approval on their phone. Questions about anything Lumogis knows get a sentence saying to ask in Lumogis, unless the household has set up recognising people (off by default): then a person whose voice Voxprint recognises, with their phone in the same room, hears their own answer. See [Home Assistant and cameras](guides/home-assistant.md).
- **Lumogis at Home Assistant speakers (optional):** the component in **`clients/home-assistant/`** makes Lumogis the conversation agent of Assist speakers. A speaker answers general questions, reads the house and operates ordinary devices through one checked path, never locks, alarms, garages or gates; some commands wait for a yes on an admin's phone. It keeps documents, mail, notes and who is home to itself unless recognising people is set up. See the [Home Assistant guide](guides/home-assistant.md#use-lumogis-at-a-speaker).
- **Search the web from chat (optional, off by default):** an admin turns it on in **Settings → Web search**; a member turns on **Search the web** under the **+** in a chat. A model on this computer writes a short query from the member's message, a self-hosted SearXNG looks it up (Brave and Mojeek), and the results reach the answer as untrusted outside text, listed under **Looked at:** as links; the step list shows the exact words sent. Members can search only while their privacy level allows online lookups. A searched turn runs without tools. See [Turn on web search](deployment/quickstart.md#turn-on-web-search).

Self-hosters configure the stack via `.env` (see `.env.example`), Compose overlays for optional profiles, and Caddy for TLS and routing.

---

## Knowledge Graph

An optional knowledge graph layer relates extracted entities beyond flat search; basic chat and retrieval do not require it.

- The knowledge graph is **AGPL-3.0-only** and ships in this repository (**[ADR 239](decisions/239-lum-855-kg-publication-as-built.md)**). It runs in **`service`** mode: the `lumogis-graph` HTTP capability service beside Core, enabled with the **`docker-compose.falkordb.yml`** and **`docker-compose.graph.yml`** overlays. Falkor-backed stacks are activated only when operators add those overlays.
- **`GRAPH_MODE`** selects **`disabled`** (fresh default — no graph bootstrap noise), **`inprocess`**, or **`service`** and must be paired with the matching overlays. **`service` is the only mode that works on the standard Core image.** The image copies `orchestrator/` only, so it never contains `services/lumogis-graph/`, and **`GRAPH_MODE=inprocess` needs a Core build that includes it**. Without it the graph plugin fails to load ("Failed to load plugin: graph") and the graph stays off — chat and ingest continue without KG wiring.
- **Settings → Knowledge graph** (for admins; members see a read-only page once the graph is on) explains what the graph adds and costs (about 2 GB more memory, about 10 GB in total), says whether it is on and whether this machine has enough memory. On an install from the two Release files it has **Turn on** and **Turn off** buttons (the images are published as `ghcr.io/lumogis/lumogis-graph`, and FalkorDB runs from its upstream `falkordb-server` image; the Release `docker-compose.yml` carries both under a `graph` profile that stays off until switched on); below the memory threshold the admin can still turn it on after confirming. On a git checkout it shows the written steps. Admins also see a dismissible offer line in **System status**. Steps: [quickstart § Turn on the knowledge graph](deployment/quickstart.md#turn-on-the-knowledge-graph).
- In **`service`** mode, Core forwards webhook and context traffic to the graph service; the in-process graph plugin stays inactive so work is not duplicated.
- The **`query_graph`** tool can be bridged to the out-of-process service; **`GRAPH_WEBHOOK_SECRET`** (or an explicit Core opt-in documented for insecure-missing-secret scenarios) is required for that proxy path when **`GRAPH_MODE=service`**—otherwise the bridge stays closed.
- Capability manifests may advertise an operator **`management_url`** for a linked admin page where implemented. It is optional and unset by default (the knowledge graph service advertises one only when `KG_MANAGEMENT_URL` is set). Household admins manage the graph in Lumogis Web: **Settings → Knowledge graph** has the review queue, fine-tuning and background checks, and **Settings → Names Lumogis won't learn → Household** has the household list of names.

Operators enabling **`service`** mode should coordinate `GRAPH_MODE`, KG base URLs (`KG_SERVICE_URL` / `CAPABILITY_SERVICE_URLS`), shared webhook secrets (`GRAPH_WEBHOOK_SECRET`), and capability discovery using the header of `docker-compose.graph.yml` and [`services/lumogis-graph/README.md`](../services/lumogis-graph/README.md).

---

## Memory & Entities

Structured memory and extracted entities sit alongside search so chat can draw on scoped records, not only raw documents.

- Memory uses **personal**, **shared**, and **system** scopes for isolation and household-wide context where configured.
- Entity extraction stores and links entities through ingestion and session flows.
- Context assembly applies a **context budget** before model calls so prompts stay bounded.
- **What Lumogis knows** — members browse the entries Lumogis has learned (people, organisations, projects, concepts, other) with counts per kind, see which of their documents, chats and AI-tool additions mention an entry, see which entries appear together (with a map on request), rename an entry or edit its other names, correct what kind it is, merge two entries that are the same, with a History that can undo a merge, split an entry that is really two, and delete an entry so Lumogis does not learn its names again (with a list of those names, an offer to re-read the documents that mentioned it, and **Hide** for entries other members share). Works with the knowledge graph on or off; the map follows a rename or an undo within a day. See [`guides/what-lumogis-knows.md`](guides/what-lumogis-knows.md).

---

## Notes & Voice

Notes (the **Notes** item in the nav, at `/capture`) and optional speech input complement chat and ingest.

- **`/capture` is your notes**: a grid of cards that show each note's own words, newest edit first, and a **+** button. A note opens as a quick editor with no Save button: it saves itself a moment after you stop typing and when you leave it, and a bar under it adds photos (camera and library) and voice before the note has any words. The note sits in a frame like its card, with the **Use in chat** switch and the bar right under the text; the switch's (i) explains, with an example, that chat can draw on the note. Everything typed, photographed or recorded is kept on the device first and uploaded from there, so a new note written with the connection off shows **Not synced** and uploads by itself once Lumogis can reach the server while it is open (a note already on the server opens read-only while offline). Nothing uploads while the app is closed.
- **Checklists, pinning and a notes search box:** **Checklist** turns a note's lines into items with boxes (ticked items fold away and stay part of what chat can recall); a pinned note stays under **Pinned** at the top; a search box above the notes finds part of a word in any note's title, text, link or voice transcript, and offline it searches the notes kept on this device.
- **Learn from this note:** on request, Lumogis picks out the people, organisations, projects and ideas in a note and adds them to **What Lumogis knows**, in the background, with the local model. **Learn again** after an edit replaces what that note contributed; an entry's **Mentioned in** lists the notes that name it (each member sees only their own). Saving a note learns nothing by itself.
- **A saved link's page is read** (needs the privacy level **Local AI + online lookups**): about 20 seconds after a note with a link is saved, Core reads that page in the background (public addresses only, three links per note, never a link that looks private or one-time unless the member asks), keeps its words with the note, and finds them in the notes search and, as untrusted web text with tools off, in chat.
- **Every capture is a note chat can use as soon as it is saved**, with no separate step. Each save replaces the note's text in chat recall. If the embedding model or the vector store is down, the save still succeeds, chat recalls nothing for that note rather than its old wording, and Lumogis catches up on its own. A per-note **in chat** switch (API) keeps a note out of chat and removes any household copy. Notes that were still waiting in the Inbox before this stay out of chat until the member accepts a one-time offer (API). A voice recording is transcribed automatically when speech-to-text is on, and the transcript joins the note's text; photos add no text.
- **Notes grid and editor** — the Compose, Inbox, Outbox and Archive tabs are gone. A shared page or text (`/capture?title=&text=&url=`) opens a new note in the editor, filled in; links in the text show as links; tags show as read-only chips; notes that were waiting in the Inbox get a one-time offer to use them in chat; a note can be deleted after a confirmation.
- **Authenticated capture ledger APIs** under **`/api/v1/captures`** create, list, update and delete the signed-in member's notes, with attachments and transcription on any note. Rows report `in_chat` and `recall_state` (`current` or `catching_up`). Deleting a note removes it from chat recall and household copies, then its row and files.
- **Semantic search** over captures versus ordinary **`documents`** remains uneven—treat capture-oriented discovery as still catching up to library search.
- **Push-to-talk** transcription via **`POST /api/v1/voice/transcribe`** accepts short audio uploads and returns plain text for an editable field. **On by default in an install from the Release files** (a local Speaches engine under the `stt` Compose profile; Lumogis installs the speech model itself) and **off** in a source checkout, where you opt in with the STT Compose overlay (`STT_BACKEND`). Dictation shows "Listening…" with a level meter while you speak and says why when it fails (speech-to-text off, model still downloading, engine not answering). Browsers give a page the microphone only over HTTPS or at `localhost`, so phones and other computers need **Settings → Home address**. A lightweight **`fake_stt`** backend supports tests and scaffolding; an in-process engine is not built.
- **Save to Lumogis** from other apps: an iPhone Shortcut with a phone key that can only save, the installed app's share menu on Android, and a browser bookmark. See [Share to Lumogis](guides/share-to-lumogis.md).

**Talk** (the button beside Dictate) has a spoken conversation: Lumogis listens, sends what you said as a saved chat question, speaks the answer with the household's own voice (`POST /api/v1/voice/speak`, a Kokoro voice in the same Speaches engine; the browser's on-device voice when there is none) and listens again; tapping interrupts. Read aloud uses the household voice on a device with none of its own. Nothing leaves the computer and no online voice is used. Speech costs about 3.9 GB of disk with the voice included (3.0 GB on arm64), and about 0.9 GB of memory while it transcribes (about 1.3 GB with the voice loaded too); see the [quickstart](deployment/quickstart.md#speech-to-text) to turn it off. In a checkout, use the STT Compose overlay and the environment knobs from operator docs.

---

## Lumogis Web

The first-party SPA is the primary household UI: chat, search, approvals, and Me/Admin settings on the same origin as Core via Caddy.

- **Shell** — collapsible primary sidebar (persisted per browser) that also holds the chat list on a desktop (your chats, then **Shared with the household** with who shared each), bottom navigation and a **Chats** drawer on small viewports, one sheet and dialog style on a phone, profile menu in the header, and **Settings → Look and feel** for light/dark theme — see **[ADR 310](decisions/310-lum-1048-phone-polish-part-b.md)**.
- **Settings** has five groups: **You · AI models · Privacy and data · Apps · Household** (the last for admins). **Settings → AI models** holds the household default model new chats start with (an admin picks it), the models on this computer with the memory they need and a **Fits** / **Tight** / **Too big for this computer** badge, the keys for online AI, answer ratings and better search ranking. **Settings → Privacy**, the first page of **Privacy and data**, holds the privacy level. Optional parts (Email, Feeds and web pages, Paperless, Knowledge graph) show only once set up, or as an **Add** row for someone who can set them up; admins see each part's status on **Settings → Apps**. Old Settings addresses redirect — see **[ADR 309](decisions/309-lum-1061-settings-structure.md)**.
- **Me**: profile (including password change), connectors (with **Test connection** for stored credentials — **[ADR 218](decisions/218-lum-834-connector-test-connection.md)**; on/off toggle and per-field set/not-set rows without decrypt — **[ADR 219](decisions/219-lum-834-connector-enabled-and-field-presence.md)**), **What Lumogis may do** (`/me/permissions` — plain-language Ask/Do for send vs tidy-mailbox actions, applies to all mailboxes — **[ADR 220](decisions/220-lum-849-autonomy-surface.md)**), LLM providers, keys for connected AI apps while they are turned on (read-only or read+write scope at mint time), **notification routing preferences** (editable matrix), **My activity** (personal audit log with date presets and event-type filters), export, tools/capabilities overview, **shared items** inventory for household-published documents, entities, and conversations, and sources for paperless, RSS, and page feeds (**Settings → Feeds and web pages** and **Settings → Paperless**) — add, edit, pause/resume, sync and remove (**ADRs 215**, **217** and **226**) with an optional first-run paperless setup offer in the zero state (**[ADR 221](decisions/221-lum-282-paperless-onboarding-offer.md)**).
- **Conversation history:** every chat in Lumogis Web is saved on your instance as you go and listed straight away, newest first, on every tab and device. Reopen it from the list, continue it where you left off, rename it, or delete it everywhere (the messages, the summary and their search and graph entries). A short summary goes into memory 30 quiet minutes after you stop, or as soon as you start a new chat or share the chat. Chats from before the update are not added to memory unless you continue them. See **[ADR 074-lum-162](decisions/074-lum-162-conversation-history-ui.md)** and the saved-chats decision in the same series.
- **Chat controls:** copy (answers and code blocks), Regenerate the last answer, edit and resend an earlier question, Retry without a duplicate question, **Cut off** answers with **Continue**, Esc to stop and Ctrl/⌘+Shift+O for a new chat, follow-the-answer scrolling with **Jump to latest**, and tables, nested lists and highlighted code in answers. Sources open the library document with a short snippet. Regenerate and edit keep the earlier version (switch between versions with the ‹ 2/3 › arrows) and ask the model again, tools included: in Do mode an action can run again, so Lumogis asks first when the answer ran a write action.
- **Chat on a phone and a screen reader-friendly icon row:** Copy keeps headings, lists, tables and web links when pasted (the Markdown source stays as plain text); **Read aloud** uses only voices the browser reports as on-device; thumbs up and down per answer are saved per member, and admins see per-model counts (never who rated what). The phone shell does not bounce, zoom on a text box or hide the tab bar, and the typing box sits on the keyboard.
- **Suggested follow-up questions:** after an answer has finished, Lumogis Web asks the same model for up to three short follow-up questions and shows them under the newest answer of a writable chat; a tap sends one as the next question. Not stored; the call sees only that question and answer (no retrieval, memory, tools or history) and follows the privacy level. Skipped for a local model that Ollama runs mostly on the CPU. Under an answer made with names and numbers hidden, only a model on this computer writes them. **Settings → Look and feel → Suggest follow-up questions** turns it off on that device (no request is made).
- **Chat tools:** **Fork from here** copies a chat up to an answer into a new chat; **Export** saves a chat as Markdown or plain text from your browser; **Pin** keeps up to 50 chats at the top of the list; **Temporary chat** is not saved, listed or learned from (documents, memory and personal instructions are still used to answer, and an online model's provider still receives the messages). Earlier versions of an edited or regenerated message are kept until you delete the whole chat.
- **Searching your chats:** the **Search** page and the chat list search the words of your own saved chats (titles, your questions and the answers; every word in one message, as part of a word, any case), newest activity first, with the matching words marked. A result opens the chat at the message, and says when the match is in an older version of it. Chats other members shared are found by their shared summary only; temporary chats are never saved, so never found.
- **How an answer was made:** under each answer a member sees which model wrote it and can open **Searches and tools used** (documents searched, files read, tools called; never their arguments or results). A reasoning model's thinking sits in a collapsed block above the answer and is kept out of the answer text, summaries, memory and the knowledge graph. The bundled Claude model always thinks; its `config/models.yaml` entry only decides whether Lumogis asks to see it. A long chat offers **Start a new chat with a summary**.
- **Projects:** a project groups chats with their own Library files (up to 20, each read from the Library every turn as the person asking, so a shared project's file reaches another member only when its document is shared) and instructions (up to 2,000 characters, added after the member's own), and it is a boundary for **chat memory**: a chat in a project recalls only chats in that project, and a chat in no project recalls no chat that sits in a project the member can see; notes stay out of project chats. **What Lumogis knows** and the Library stay household-wide (an entry learned in a project chat is known everywhere), and memory search over MCP (for example from a desktop assistant, when connected AI apps are turned on) does not follow projects. A chat's summary still shows outside its project in an entry's "mentioned in" list, the recent-chats list (also over MCP) and the weekly review. A project can be shared with the household; only its owner edits it. Chat search takes an optional project and has an **All projects** button on the project page; **From your Library** is in a chat's Add menu.
- **Attachments in chat:** add files and photos to a message with the paperclip, by drop or by paste. Core reads each file straight away (up to 10 per message; photos 20 MB and 40 MP, documents 200 MB; scanned PDFs read for their first 20 pages) and places its text first in what the model is given. A model that can see images also gets up to 4 photos per request, as resized copies without location or camera data; other models get the text only. Attachments are personal to the member, and sending the message files the copy in their **Library**. `GET /api/v1/ingest/limits` gives the chat and Library pickers the same limits.
- **Personal instructions:** each member can tell Lumogis about themselves and how they like answers (**Settings → How Lumogis answers you**, 1,000 characters per box, with a switch). While on, they are added to every Lumogis Web chat of that member only (plain or with attachments) in the system prompt, and their size comes off the chat history share. Included in the member's data download and deleted with the account; a line by the chat box shows while they are on. They go to an online AI service with the message when the privacy level allows one. They guide a model; they do not change permissions or privacy.
- **Email triage (`/email`):** unified cross-mailbox lanes with a per-mailbox label on cards when multiple owned mailboxes are connected (**[ADR 213](decisions/213-lum-821-unified-mailboxes.md)**), inline local search (**[ADR 211](decisions/211-lum-819-email-search.md)**), IMAP signal inbox with classification, moving mail between categories and a **Recently sorted** tab at **`/email/sorted`**, snooze/done, bulk triage and keyboard shortcuts, reply/reply-all/forward/**compose-new** with a From picker and **`Name — address`** labels resolved on demand (**[ADR 214](decisions/214-lum-831-sending-address.md)**), approval cards, attachment review and filing at **`/email/attachments`** (with per-mailbox activation toggles, rules, filed-from-email list, and per-mailbox paperless overlap consent when creating *Always file* rules — see **[ADR 192](decisions/192-lum-728-paperless-mailbox-overlap.md)** and surface routing **[ADR 193](decisions/193-lum-742-email-surface-routing.md)**), inbox cleanup and organize (with paperless starvation guards — **ADR 191** arc), body read view as extracted text (**[ADR 207](decisions/207-lum-810-email-body-read-view.md)**; text-only IMAP fetch **[ADR 208](decisions/208-lum-814-text-only-imap-fetch.md)**), OAuth Outlook connect, sender unsubscribe, OAuth refresh failure classification (**ADR 196**), SMTP send opt-in error surfacing (**ADR 197**), post-setup send enablement on mailbox cards (**ADR 198**), mailbox-host invariant enforcement (**ADR 200**), and shared-projection Message-ID locate for quote/reply (**[ADR 212](decisions/212-email-shared-projection-message-id-locate.md)**) — see **`docs/LUMOGIS_REFERENCE_MANUAL.md`** §Email and **ADRs 175–219** (connectors **218**–**219**).
- **Recoverable failed sends:** **Approvals → Messages that didn't send** lists terminal failed sends for 30 days with read-only body, explicit sent-log outcome (sent / partially sent / not sent / unknown), attachment availability, and **Save to Drafts** (mailbox recovery, not composer restore) — see **[ADR 202](decisions/202-lum-793-failed-send-recovery.md)** (builds on **[ADR 201](decisions/201-lum-762-action-proposals-claim-not-queue.md)**).
- **Unified document library:** `/documents` lists uploads, watched-folder ingest, paperless, and email-filed documents in one browseable list with origin badges and scoped actions, a page at a time, with a search by name.
- **One search across everything:** `/search` finds documents (by name and by content), chats, notes, projects, entries and email, each in its own group, narrowed to one kind or one project; every result opens its item (an email opens the mail search on the same words). With nothing typed it shows the latest items. Chat's file search also finds a document by its name.
- **Voice dictation in composer fields:** reusable push-to-talk button when STT is enabled — see **[ADR 188](decisions/188-voice-dictation.md)**.
- **Household sharing (documents, entities, conversations):** owners publish library documents, search entities, or conversation summaries to shared scope; members discover shared material through Search, Library filters, and shared-items views; graph mode cascades document entities into shared stores when enabled.
- **What Lumogis knows (`/entities`):** reached from Search; entries by kind with counts, a **Mentioned in** section and a **Connections** section (which entries appear together, with a map on request) on each entry page (only items you can open), an owner-only **Edit names** dialog, **Delete…** and **Hide from my list**; **Names Lumogis won't learn** at `/me/wont-learn`. No new top-level navigation item.
- **Household invites:** admins mint single-use invite links with optional shared-scope gate for new members; redeem flow sets credentials and optional welcome onboarding.
- **First-run onboarding:** skippable four-step tour when auth is on (Welcome, Add a first document, Local or online AI, Done; members start with Your household); it asks for no address or token and writes only its own completion. **Upload a file** and **Set up an online AI** finish the tour while navigating to the Library or **Settings → AI models** (the button is **Choose local or online AI**) (not behind a stuck modal overlay) — see **[ADR 221](decisions/221-lum-282-paperless-onboarding-offer.md)**. Lumogis downloads its AI models itself after it starts and the first page (and a notice on every page after sign-in) shows the progress; an empty chat always shows starter questions; every page's (i) links to its help page and the account menu and phone More sheet have a **Help** item.
- **First wow moment:** guided first-query and entity-discovery cards with server-owned readiness and dismissal — see **[ADR 075](decisions/075-lum-216-first-wow-moment.md)**.
- **Admin**: users (import/export, password reset, member counts, last-active, promote/demote), connector credentials (including household and instance-system tiers where exposed), per-user connector permissions, MCP tokens (list/revoke only), shared-items oversight, audit, diagnostics, **search and retrieval settings** (BGE reranker toggle with pending-restart honesty), and a read-only **feature flags** table.
- **Admin stack health:** read-only **System status** panel combining curated admin diagnostics with stack-control service rows (no Docker socket in Core) — see **[ADR 074-lum-178](decisions/074-lum-178-stack-health-dashboard.md)**.
- **Admin safety playground** — run a curated injection test suite and ad-hoc probes against live ingest, retrieval, tool-result, secrets, and action-policy defences; dry-run only (no persistence, hooks, or audit writes); disable with **`SAFETY_PLAYGROUND_ENABLED=false`** — see **[ADR 168](decisions/168-lum-141-safety-playground.md)**.
- **Admin Ollama:** discovery, async model pull with job polling, and model delete via typed **`/api/v1/admin/ollama/*`** routes, on **Settings → AI models** (Models on this computer: size, memory needed and a Fits / Tight / Too big for this computer badge, plus four suggested models; the same page sets the household default model new chats start with) — see **[ADR 088](decisions/088-lum-451-ollama-api-v1-promotion.md)**.
- **Standard local model:** Gemma 4 12B on a new home that can run it (recommended: 32 GB of memory and an NVIDIA graphics card with 12 GB). Smaller computers use a small model, and Lumogis says that its answers will often be wrong. An existing install keeps its model and gets an offer under **Settings → AI models**.
- **Admin disaster-recovery backup:** last verified snapshot metadata (age, size, store coverage, stale warning) on **System status** — see **[ADR 098](decisions/098-lum-185-backup-restore.md)** and **`docs/guides/backup-restore.md`**.
- Password change for self-service and admin-led reset are implemented; **email-based forgot-password** ships when an operator enables **Settings → Email Lumogis sends from** with a proven send test (**[ADR 209](decisions/209-lum-65-forgot-password-reset.md)**).
- Older FastAPI-hosted HTML pages (dashboard, settings, graph views, backup, and similar) still exist for compatibility; full replacement by Lumogis Web is not claimed as finished.

**`LUMOGIS_PUBLIC_ORIGIN`** is optional: when it is unset Lumogis accepts the address in the browser (still the right setting for a TLS tunnel). Email password reset and other emailed links need it pinned, because Lumogis never builds an email link from the request's `Host`. Align trusted proxy settings if TLS terminates in front of Caddy.

---

## Search & Retrieval

Retrieval combines structured metadata with dense vectors (and optional hybrid / sparse paths) so questions can pull relevant chunks under per-user isolation.

- Qdrant-backed search applies household-union visibility filters (personal plus shared scope where the member is allowed).
- **Find a file by its name in chat:** with a model on your computer that cannot use tools, a question that clearly asks for a file ("find my CV", "what does my lease say about pets", "Finde meinen Mietvertrag") brings in up to two files you can see whose name matches, and they show under **Looked at**. A name for another person, year or month does not count as a match. English and German; other questions are unchanged, and online models get no file this way.
- **Ask about a document:** the document page's **Ask about this document** opens a new saved chat with the document attached; **`POST /api/v1/chat/attachments/library`** attaches a Library document you can see by its id (201; 404 `document_not_found`, 409 `document_not_indexed`, 429). The document's text is read again on every question within what you can still see, so one that is deleted or no longer shared stops being used. The separate document chat (`document_id` on `POST /api/v1/chat/completions`) was retired and is refused with 422 `document_chat_removed`; the old address `/documents/:documentId/chat` opens a new chat with the document attached.
- **Entity search and sharing:** **`GET /api/v1/kg/search`** lists entities for the signed-in user; owners can publish or unpublish entities to shared scope from Search.
- Composed prompts sent to a **cloud LLM** (if configured) include retrieval excerpts and bounded context—not the entire local corpus; connectors still reach their own external APIs when used.
- **BGE reranker (admin UI):** household admins enable or disable the cross-encoder reranker from the Better search ranking section of **Settings → AI models**; changes may require an orchestrator restart; System status shows live reranker health when active.
- **Auto-RAG (on by default; `LUMOGIS_AUTO_RAG_ENABLED=false` turns it off):** before each OpenAI-style **`POST /v1/chat/completions`** turn, Core may pull a small slate of relevant **`documents`** chunks (same visibility rules as **`search_files`**), optionally rerank with the configured BGE cross-encoder, wrap them through the injection sanitiser when enabled, and prepend them to the assembled context so the model does not need to call **`search_files`** first. **`search_files`** remains available and dedupes chunks already injected in the same request (matched by Qdrant point id). Operators should expect extra latency (embed + vector search + optional rerank) when auto-RAG is on; the first reranker batch after a cold process start can take seconds while the model loads. **Privacy:** injected **`document:{file_path}`** attribute tokens and chunk text follow the same exposure class as explicit **`search_files`** results—they are sent to whichever LLM you configure for that chat.

---

## Auth / Users / Credentials

Household auth and connector secrets are centered on Core with encrypted storage and scoped visibility.

- Accounts use **`admin`** vs **`user`** roles; on a new install the first person to open Lumogis creates the admin account (**Create the admin account**), or `LUMOGIS_BOOTSTRAP_ADMIN_*` in `.env` creates it at start-up; admins can invite members and gate **`allows_shared`** per user.
- **Sign out everywhere** (**Settings → Profile**) signs a member out on every device, revokes their connected AI app (MCP) tokens and removes their browser notification subscriptions; every sign-out of a member's credentials (password change or reset, disable, role change) also ends their open live-update connections. Signing out everywhere, disabling, demoting or deleting an account and changing its password also cancel an open password-reset link and its waiting mail. Someone who still reads the member's mailbox can ask for a new link, so when a device is lost, change the mailbox password too.
- **Sign-in** is always required (`AUTH_ENABLED` is ignored); JWT access tokens and refresh via httpOnly cookie under **`/api/v1/auth`** implement session rotation.
- **Keep me signed in** is a checkbox on the sign-in page, ticked by default; without it the sign-in ends when the browser closes, or after 24 hours with Lumogis closed.
- **Delete my account** (**Settings → Profile**) offers a download first, asks for the password, and removes the account with everything Lumogis holds for that member. The only admin cannot delete their account.
- **Privacy levels** (**Settings → Privacy**): **Local only** (the default on a fresh install), **Local AI + online lookups**, **Online AI, cleaned** and **Online AI allowed**. At **Online AI, cleaned** a question goes online only with the names and numbers Lumogis finds hidden, after the person asking has read and sent the text; the real names are put back at home ([guide](guides/online-ai-cleaned.md)). It needs the text cleaner (**Settings → Text cleaner**, 14 GB of memory). Members can choose a stricter level for themselves, never a looser one; blocked remote calls are audit-logged and chat falls back to local Ollama when configured.
- **What went online** (**Settings → Privacy and data**) counts the chat questions that went to an online AI model this week and last week, with the models, what was sent along and the chats. Admins see counts per member, not the questions.
- Connector credentials are encrypted (including rotation-friendly key handling); saved secrets are not shown again in the UI after save.
- Credential resolution walks **per-user**, **household**, then **instance-system** tiers where configured; decrypt failures fail closed without silent fallback across tiers.
- **Connector permissions** (**Ask** / **Do** / blocked) are **per-user**; the **What Lumogis may do** page (`/me/permissions`) is the primary household-facing surface for email send vs tidy-mailbox Ask/Do (**[ADR 220](decisions/220-lum-849-autonomy-surface.md)**); APIs also exist for admins to manage others; optional **scope arrays** grant fine-grained capability permissions declared on manifests; legacy global permission endpoints are deprecated.
- LLM provider keys, CalDAV, IMAP mailboxes, ntfy, and similar integrations use the connector and credential models described in the reference manual.
- **Password recovery** is phased. The login screen always states how to recover: ask a household admin, or use the operator CLI. An admin can additionally enable **email reset** at **Settings → Email Lumogis sends from**, which requires an operator-configured transactional mailer that has **passed a live Send test** — configuration alone is never taken as proof of delivery. When enabled, the public request path is protected by a self-hosted **ALTCHA** proof of work (no cloud CAPTCHA — a household box should not phone home to verify its own users) and per-IP/per-address rate limits, and answers identically whether or not the address has an account. Reset mail is queued durably and sent by a background job, so it arrives seconds after the request. SMS reset is out of scope.

Treat the deployment as a trusted LAN; wide internet exposure requires extra hardening beyond the default assumptions.

---

## MCP & Tool Catalog

MCP exposes a **curated** subset of Core abilities over streamable HTTP at **`/mcp/`** (trailing slash sensitivity applies to some clients); it is transport for external agents, not the full internal tool registry.

**Off by default.** Connected AI apps work only when `LUMOGIS_MCP_ENABLED=true` is set. Otherwise **`/mcp/`** answers 404, no key for an AI app can be made, **Settings** does not list **Connected AI apps**, and **`GET /capabilities`** lists no tools. Phone keys and speakers are not affected. See [the decision](decisions/421-lum-1192-connected-ai-apps-off.md). The points below describe it while it is on.

- Per-user opaque MCP tokens can be minted and revoked with optional **`mcp:read`** / **`mcp:write`** scopes; omitted scopes mint read-only tokens; MCP gates expect a JWT or an **`lmcp_…`** token; the legacy shared **`MCP_AUTH_TOKEN`** is refused.
- **Read tools** include memory search, entity lookup, context building, and **`recall`** (hybrid semantic + keyword + graph + temporal fusion).
- **Write tools** (**`add_memory`**, **`add_entity`**, **`add_relation`**, **`forget`**, **`update_observation`**, **`checkpoint`**) require a token carrying **`mcp:write`**; memories land in bank-scoped Postgres and Qdrant with optional graph projection.
- **Results and errors:** every tool publishes a title and a typed result (the text answer holds the same data). A refused call names the field and the allowed values; an unexpected failure gives a short sentence and no internal detail. A slow call does not hold up the rest of Lumogis, and one member's writes run one after another.
- **Same computer only:** **`/mcp/`** answers on `localhost`, `127.0.0.1` and `[::1]`, with or without a port; other names and addresses are refused.
- **Cursor stdio bridge** — AGPL package **`clients/lumogis-mcp/`** forwards MCP over stdio to Core **`/mcp/`**; install with **`make lumogis-cursor-install`**.
- Disabled users trigger MCP token revocation in the same transactional flow where the adapter supports it; in-flight JWTs remain valid until their TTL as documented.
- The unified **tool catalog** describes tools and transports (**LLM loop**, **MCP surface**, **catalog-only** observation); **`GET /api/v1/me/tools`** exposes read-model permission labels (**ask** / **do** / **blocked** / **unknown**) without granting rights.
- **`LUMOGIS_TOOL_CATALOG_ENABLED`** defaults **on** when unset; when **off** (explicit **`false`** / **`0`** / **`no`**), the LLM loop does not merge healthy out-of-process capability tools. When **on**, capability tools merge only with valid bearer trust and healthy endpoints, and teardown runs after each request so capability tools do not leak across turns.

---

## Mobile / Offline / Fallback

Lumogis Web targets responsive browsers and companion mobile use; intelligence stays server-side.

- Phase **2** mobile-oriented UX is shipped as an MVP.
- A **PWA** layer includes manifest and service worker work (**precache** and push-related boundaries); this is **not** a full offline product—runtime caching of private **`/api/*`** responses is excluded by policy from the service worker design described for Web Push. Lumogis Web tells people it can be installed: a phone step in the tour, **Settings → Phone app** with a locally drawn QR code, an iPhone Add-to-Home-Screen sheet, an Install button where the browser offers one, and a QR code for invite links.
- **Web Push** MVP ships with VAPID **`pywebpush`** flows, explicit permission UX, minimal payloads, and service-worker **`push`** / **`notificationclick`** handling; generic push on every action type is not claimed.
- **Secure address at home** (Settings → Home address): a free `https://….homes.lumogis.app` name with a real certificate, for phones and laptops on the home network, so app install, voice input and push work there with nothing installed on the device. Home network only; turning it on publishes the name and this computer's private address in public DNS. See [remote access § Secure address at home](deployment/remote-access.md#secure-address-at-home).
- **LibreChat** remains an optional Compose profile for OpenAI-style chat against **`/v1/*`**—not the household identity surface.

Daily digest and connector-backed notifications remain alternatives where browser push is unavailable or undesirable.

---

## Lumogis Search (desktop overlay)

AGPL-3.0-only Tauri 2 overlay at **`clients/lumogis-search/`** — included in the public export. Connects to your household Lumogis server (no local stack in the installer).

**Personas A and B** share the same client-only Search installer (`lumogis-overlay-*`); only the configured server URL differs — localhost for **Persona A** (Docker Compose on the same machine) vs a household URL for **Persona B**. See the [Persona A / B distribution matrix](LUMOGIS_REFERENCE_MANUAL.md#persona-a--b--distribution-matrix) and [Persona A install steps](../clients/lumogis-search/README.md#persona-a--docker-track-localhost).

- **Memory search:** global hotkey frameless UI calling **`GET /api/v1/memory/search`** with OS keychain session storage — see **[ADR 069](decisions/069-lum-329-tauri-search-overlay.md)** and **`clients/lumogis-search/README.md`**.
- **System tray:** menu with **Show Lumogis** and **Quit** for summon/recovery when the overlay is hidden (alongside the global hotkey) — see **[ADR 090](decisions/090-lum-457-system-tray-all-personas.md)**.
- **Settings panel:** persona-aware layout (client-only server URL, library roots, admin ingest paths, push upload, restart-required banner) — see **[ADR 091](decisions/091-lum-463-persona-aware-search-settings.md)** and **[ADR 071](decisions/071-lum-397-tauri-overlay-auth-ingest.md)**.
- **Build:** **`make search-dev`** / **`make search-build`** (or **`cd clients/lumogis-search && npm run tauri:build`**).
- **Public release CI:** **`.github/workflows/search-overlay-build.yml`** exports to the AGPL tree; **`search-v*`** tags on **`lumogis/lumogis`** produce installer artefacts — see **[ADR 082](decisions/082-lum-433-search-overlay-public-ci.md)**.
- **Export boundary:** **Lumogis Search** is the desktop client in the public AGPL tree — see **[ADR 081](decisions/081-lum-434-export-boundary-reconciliation.md)**.

---

## Capabilities / Plugins

Extensions split between **in-process plugins** and **out-of-process capabilities**.

- **Plugins** load inside Core under controlled import rules; only first-party modules are permitted — community code must run out-of-process.
- **Capabilities** are separate HTTP services advertising **`GET …/capabilities`**, **`GET …/health`**, and manifest-declared **`POST …` invoke paths** with bearer trust from Core; capability containers must not receive Core Postgres/Qdrant credentials.
- **Capability invoke contract v1** — manifests declare per-tool invoke paths, a versioned request/response envelope, structured errors, optional auth modes, and optional **`permissions_required`** scopes; see **`docs/extending/capability-contract-v1.md`** and **[ADR 169](decisions/169-lum-41-capability-invoke-contract-v1.md)**.
- **First-party allowlist** — operator-maintained **`orchestrator/first_party_capabilities.txt`** pins trusted capability ids to expected discovery origins; anything else is **community (untrusted)** and is refused from the LLM catalog by default.
- **Community egress containment (optional)** — Docker Compose overlay places community containers on an isolated network and routes outbound traffic through a Squid proxy that allowlists only declared **`external_endpoints`**; Core dispatches community capabilities only when a containment marker lists them — see **`docs/guides/capability-egress-containment.md`** and **[ADR 173](decisions/173-lum-618-container-egress-enforcement.md)**. In chat, a tool of a capability that declares **`external_endpoints`** is treated like a write: it is not run in an answer that holds text from documents, the web or earlier answers until chat can ask for approval.
- A **mock capability** service exists for contract and CI smoke tests behind an optional Compose overlay—not part of the default stack.

---

## Agentic Delivery

“Agentic” behaviour here means the shipped bounded loop of model completions, optional tool calls, permissions, and audit—not an unconstrained autonomous runtime.

- Chat flows run a **bounded** tool-calling loop with **`run_tool`** execution and connector permission checks (**Ask** vs **Do**) plus optional **capability scope** grants.
- **Action proposal execution:** approved proposals use atomic **`claim_by_id`** over synchronous execution — failure is terminal on the first attempt (no background drain or retry ladder) — see **[ADR 201](decisions/201-lum-762-action-proposals-claim-not-queue.md)** (amends **[ADR 040](decisions/040-action-proposals-atomic-claim.md)**).
- **Failed-send recovery:** terminal failed email sends remain listed on Approvals with **`list_recoverable_sends`**; recovery writes a draft to the user's mailbox via **`email_save_draft`** rather than re-opening the composer — see **[ADR 202](decisions/202-lum-793-failed-send-recovery.md)**.
- **Injection defences** — ingest sanitisation, optional secrets scanning on user-authored config, and optional tool-result scanning before context injection; admins can validate live rules from the safety playground.
- **Actions** carry structured audit through append-only logs; tool execution records capability calls where applicable.
- **CapabilityRegistry** discovers optional services and health for bridging tools when catalog integration is enabled.
- **Hooks** and domain **events** synchronously extend Core and plugins at documented extension points.
- **Diagnostics** give admins read-only visibility into flags, stores, capabilities, summaries, and baseline readiness signals—operator diagnosis, not automatic remediation.

---

## Deployment

Lumogis installs from published images. Each GitHub Release carries a `docker-compose.yml` and an `example.env`; in an empty folder, save them (the second as `.env`) and run `docker compose up -d`. Nothing is built and no source checkout is needed. Update with `docker compose pull && docker compose up -d`, or, as an admin, with **Update now** in **Settings → Health and backups**: it shows the release notes, takes a backup first, and goes back by itself if the new version does not start (**[Upgrading](deployment/upgrading.md#update-from-settings)**).

The seven Lumogis images (`lumogis-orchestrator`, `lumogis-web`, `lumogis-stack-control`, `lumogis-backup`, `lumogis-caddy`, `lumogis-graph`, `lumogis-cleaner`) are multi-platform (amd64/arm64) on `ghcr.io/lumogis/`, tagged `X.Y.Z`, `X.Y` and `release` (the latest release, the default `LUMOGIS_VERSION`), plus `latest` (also the newest release) and `main` (the head of public `main`). A release is published only after its files and images have been pulled anonymously by digest; its `image-digests.txt` lists those digests. In a git checkout, `docker-compose.ghcr.yml` pulls the five images that the default stack builds, instead of building them:

```
COMPOSE_FILE=docker-compose.yml:docker-compose.ghcr.yml docker compose up -d
```

### Verifying image provenance

After pulling an image, confirm build provenance against the digest you resolved (digest pins are recommended; tags can move):

```bash
gh attestation verify oci://ghcr.io/lumogis/lumogis-orchestrator@sha256:<digest> -R lumogis/lumogis
gh attestation verify oci://ghcr.io/lumogis/lumogis-web@sha256:<digest> -R lumogis/lumogis
```

The same works for `lumogis-stack-control`, `lumogis-backup` and `lumogis-caddy`. The release's `docker-compose.yml` and `example.env` are attested too: `gh attestation verify docker-compose.yml -R lumogis/lumogis`.

For convenience you can substitute a tag for the `@sha256:…` suffix (for example `@v0.4.0`); prefer digests when you need a stable verifier subject. Advanced consumers may also inspect in-manifest BuildKit provenance with **`cosign`** or **`docker buildx imagetools`**; this section focuses on **`gh attestation verify`**.

Build-from-source deployment (the developer flow) remains fully supported: in a git checkout, `docker compose up -d` builds the Lumogis images.

### Data folder check and Data check

- **Mount check at start-up.** Core writes a hidden `.lumogis-folder` marker into each data folder (workspace, uploaded documents, capture photos and voice notes, backups, and the inbox when it is outside the workspace) and records it in Postgres. If a folder it marked has lost its marker, holds another database's marker, or (on the first start after an update) lists uploaded files that all are missing, Core refuses to start and names every such folder and its fix. `LUMOGIS_MOUNT_CHECK_RESET=<folders>` re-marks folders you are starting fresh on purpose. Admin → Health and backups and `make doctor` show each folder.
- **Data check.** A nightly run (04:30; `LUMOGIS_INTEGRITY_CHECK_*`) and an on-demand **Run full check** store where disk, Postgres and Qdrant disagree; the Data check section of **Settings → Health and backups** lists the findings, including shared text that stayed searchable after sharing stopped, with per-item, confirmed, audited actions that never delete a file. See **`docs/LUMOGIS_REFERENCE_MANUAL.md`** § Data check.

### Disaster-recovery backups

Instance-scoped **automated snapshots** of Postgres, Qdrant, and (when graph is enabled) FalkorDB run via a optional **`backup`** Compose service and shared **`scripts/backup/`** toolkit:

| Command | Purpose |
| --- | --- |
| `make backup` | Run one DR snapshot now |
| `make backup-verify` | Re-verify the latest snapshot |
| `make backup-prune` | Apply retention (7 daily + 4 weekly) |
| `make restore SNAPSHOT=YYYYMMDD-HHMMSS` | Restore a snapshot (starts at once, without asking) |

Default host path: **`./ai-workspace/backups`** (`BACKUP_HOST_DIR`). See **`docs/guides/backup-restore.md`**. The legacy **`POST /backup`** JSON zip remains a lightweight logical export, not the canonical DR path.

### Licence and contributions

Lumogis is **AGPL-3.0-only**. **`LICENSE`** is the unmodified GNU AGPLv3 text; **`NOTICE`** names the copyright holder, **Proptagon Pty Ltd**, and states "version 3 only" with the SPDX identifier. Source headers carry the same holder. Contributions need the Contributor Licence Agreement (version 2.0, with Proptagon Pty Ltd as the party), summarised in **`CONTRIBUTING.md`** — see **[ADR 312](decisions/312-copyright-holder-proptagon-licence-notice.md)**.

### Contributor onboarding

The public export includes **`CONTRIBUTING-BEGINNERS.md`** at the repository root — a gentler entry point than `CONTRIBUTING.md`, with prerequisites, clone/build smoke steps, and a fenced copy-paste prompt for AI-assisted first contributions. Its template is copied into the AGPL tree at export.

---

*Something wrong or missing? [Open a GitHub Issue](https://github.com/lumogis/lumogis/issues).*
