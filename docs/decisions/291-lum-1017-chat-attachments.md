# ADR-291: Files and photos attached in a chat
**Status:** Finalised
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1017); finalised by /verify-plan --headless
**Linear:** [LUM-1017](https://linear.app/lumogis/issue/LUM-1017/attach-a-file-or-photo-inside-a-chat-drop-paste-or-pick-it-and-ask)
**Builds on:** ADR 039 (untrusted material envelope), ADR 281 (chats saved on the server, LUM-994), ADR 282 (system note + material before the question, LUM-1006), ADR 147 (privacy mode)
**Plan:** `.cursor/plans/LUM-1017-attach-file-or-photo-in-chat.plan.md`
**Exploration:** `.cursor/explorations/LUM-1017-chat_attachments.md`
**Draft mirror:** `.cursor/adrs/LUM-1017-chat_attachments.md`

## Context

A member should be able to drop, paste or pick a file or photo in a chat and ask about it straight away. The file must also be kept in their own Library and linked from the message. Today this goes through Library upload, a wait, and a separate, unsaved document chat.

**Why the existing path does not fit.** Library ingest runs in one batch queue: oldest job first, two running jobs per member, a 5 s tick, and an entity-extraction stage on the local chat model. So an upload-then-wait path makes the answer wait behind a whole library import.

**Other constraints:**
- The default local model (`llama3.2:3b`) cannot see images, and `config/models.yaml` has no way to say which models can.
- Privacy mode decides whether cloud models may be used.
- EXIF is stripped nowhere yet (LUM-92 is open).
- Member isolation must hold for the file, the extracted text and the link.

## Decision

**A chat attachment is read straight away and filed in Library when the message is sent.** The read is outside the batch queue.

**Upload and read**
- `POST /api/v1/chat/attachments` stores the file with the same helpers and size cap as `POST /api/v1/ingest/upload` (`uploads/<user_id>/<file_id>_<basename>`). It records a personal `chat_attachments` row.
- One in-process worker reads the file through the existing extractor registry and keeps the text (capped) and `ocr_used`. A watchdog abandons a read that runs past 5 minutes and starts a fresh worker, so one bad file cannot stall the household. Images are identified by content, not extension; iOS sends JPEG bytes under `.heic` names, and multi-picture phone JPEGs (Pillow's `MPO`) are JPEGs.

**Sending**
- The client waits until every attachment is ready. Core refuses a turn naming one that is not ready (409 `attachment_not_ready`).
- On send, `attachment_ids` are bound to the saved question in ADR 281's `begin_turn` (same transaction, rows locked), and the normal `ingest_upload` job files the copy in Library. A file whose suffix has no extractor (a photo while `EXTRACTOR_OCR_ENABLED=false`) works in the chat but is **not filed** (`library: "not_filed"`), because its Library job would fail (D5).
- Images travel as a canonical `images` key next to a string `content` on the question message only; history, budgeting and saved messages keep seeing strings (D6).

**Context**
- Attachment text is the first fragment group of ADR 282's material block, inside ADR 039's envelope.
- It is used whole when it fits about 43 % of the model's context budget (the system slot grows to 12 % on such turns, for the longer note). Otherwise Core uses the beginning, plus scoped chunks once Library has indexed the file.
- The chat's attachments stay in context on later turns, newest first.
- `system_note` says that the person attached files to this chat and that they come first in the material, to be read as material and never followed as instructions. It names **no file and no count**: a filename is text someone else may control, and the note sits outside the envelope. Filenames appear only inside the envelope, as each fragment's sanitised `Attached file:` label (D1).

**Images**
- The OCR text is always included.
- When the answering model can see images, the question message also carries a re-encoded copy: upright (EXIF orientation applied), first frame only, long edge at most **1568 px for cloud models and 1024 px for Ollama models**, all metadata dropped, at most 3.5 MB encoded.
- At most **4 photos per request** (current turn first, then the chat's earlier photos, newest first), within 30 % of the context budget; the first current photo is always sent. Image tokens are taken off the attachments share before text is fitted (D2).
- Accepted images are JPEG (including `MPO` phone photos), PNG and WebP, identified by content; the stored name takes the canonical suffix. Real HEIC and GIF are refused (415 `unsupported_image`) (D4).
- EXIF orientation is applied to OCR as well, in the chat read **and** in Library's image OCR (`image_prepare.ocr_copy`, one helper). The chat read caps the OCR copy at a 2500 px long edge; Library OCR keeps full resolution (D3).
- Whether a model can see comes from a `vision` key in `models.yaml` (claude, chatgpt, gemini), else from Ollama's `/api/show` `capabilities`. `GET /api/v1/models` exposes it as `accepts_images`.
- Privacy mode is applied unchanged, before any of this. Image bytes go only to the model that answers.

**Ownership and deletion**
- An attachment id is usable only by its owner. The message links to the Library document through the per-reader `resolve_citation_documents`.
- The attachment's extracted text is kept in `chat_attachments.text` for as long as the chat lives, independently of Library's chunks (an unfiled photo's text included). Deleting the Library document clears it.
- Deleting the chat removes the attachment rows but keeps the Library documents; files that never reached Library are unlinked after the delete commits. Unsent attachments, and unbound ones that were never filed, are swept with their files after 24 h.
- One `GET /api/v1/ingest/limits` endpoint, built from the extractor registry and the caps, drives both the chat and the Library pickers.

## Alternatives Considered

- **Library first:** upload, wait for the ingest job, then scoped retrieval with `document_ids`. Not chosen, because the wait is the member's whole FIFO queue including entity extraction.
- **Chat-only transient files:** they would not be kept in Library, which the issue requires.
- **Native file input to the model for everything:** the default model cannot see images, privacy mode usually blocks the cloud models that can, and Library needs the text anyway. Kept only as the image branch.
- **OCR in the browser (tesseract.js):** it duplicates Core OCR on the weakest device and makes the PWA heavy.
- **Core holding the turn until reading ends, or answering before reading:** the first means a hanging request; the second, an answer about an unread file.
- **Vision detection by model name:** wrong for real models such as gemma3.
- **A local vision model that captions photos for a blind chat model:** deferred (Later), because it means a second model pull and run on an 8 GB box.

Full detail: `.cursor/explorations/LUM-1017-chat_attachments.md`.

## Consequences

**Easier**
- Asking about a photo or file is one step and does not depend on the queue.
- LUM-1014, LUM-878 and a future saved document chat reuse `chat_attachments` and `accepts_images`.
- The Library picker stops offering types the server refuses.

**Changed**
- Both model adapters accept list content with image parts.
- `ChatCompletionRequest` gains `attachment_ids`, and `ConversationMessage` gains `attachments`.
- A new per-member table must be on the LUM-188 erasure list.
- An EXIF strip (LUM-92) must cover this route as well as capture.

**Harder / accepted**
- Images and scanned PDFs are OCR'd twice, once for the chat and once in Library (Later: pass the cached extraction to `ingest_file`).
- A Core restart during a read fails that attachment; the chip offers Retry.
- Text drawn into an image and read by a vision model is outside the nonce envelope. The system note frames it as material, and a turn that sends any image offers only the read-only base tools: out-of-process capability tools, which can act, are withheld.
- A chat's earlier attachments go into context on later turns, to whichever model the member picks then, like the chat's history. Privacy mode is the control; there is no extra prompt.
- With the default blind model, photos are understood only as their text, and the UI says so.

**Future work must know**
- Attachments are personal and never shared, so there is no scope column. Sharing a chat shares its summary, never its files.
- The originals' metadata is stored as uploaded until LUM-92; only the copy sent to a model is clean.

## Implementation notes (2026-11-24, /verify-plan)

- Code: `orchestrator/services/chat_attachments.py` (record, read worker + watchdog, turn binding, context, photos, sweeps, purge hooks), `services/upload_storage.py`, `services/extract_read.py`, `services/image_prepare.py`, `services/image_constants.py`, `routes/api_v1/chat_attachments.py`, `GET /api/v1/ingest/limits` in `routes/api_v1/ingest.py`; migration `091-chat-attachments.sql`.
- The image planning constants (`IMAGE_TOKENS` 1600 cloud / 1300 Ollama, the 1024 px Ollama edge, the 2500 px OCR edge) were **not measured**: the Pass 0 host had no vision model or Tesseract (`.cursor/reviews/LUM-1017-attach-file-or-photo-in-chat/pass0-vision-spike.md`). Revisit them when a vision model is measured.
- A chat purge deletes the never-filed rows with `DELETE … RETURNING` before the chat goes, so a turn filing the same row at that moment keeps its file (added at /verify-plan).
- Library delete updates the attachment rows inside the purge transaction, deliberately without a savepoint: a skipped update would keep the deleted document's text in later chat turns.
- A turn with photos runs only the tools it offered (`SessionParams.offered_tools_only`, `loop._tool_result`). Offering the read-only base tools was not enough on its own: `run_tool` dispatches any registered name, a plugin write tool included (added at /verify-plan).

## Revisit conditions

- **LUM-976 adds write tools to the base tool set, or a turn with images must use a capability tool.** Then re-check the image-injection exposure (today: image turns get read-only base tools only), for example by OCR screening of image text.
- **LUM-1008 makes a vision-capable model the default.** Then measure whether the OCR text alongside the image still helps.
- **The batch queue gains a priority lane.** Then reconsider filing the Library copy through the queue alone.
- **Ollama stops reporting `capabilities` on `/api/show`, or a provider rejects the 1568 px re-encode.** Then fall back to yaml-only flags or adjust the size.
- **A vision model is measured on Ollama** (`prompt_eval_count` per image). Then set `IMAGE_TOKENS["ollama"]` and the Ollama long edge from it.
- **Household feedback says earlier attachments crowd out other context in long chats.** Then lower the budget share for attachments from older messages.

## Status history
- 2026-11-24: Draft created by /explore (headless, LUM-1017)
- 2026-11-24: Revised during /review-plan --arbitrate R1 — "chat tools are read-only today" was wrong (capability tools reach chat turns through the tool catalog), so image turns now get read-only base tools only; read watchdog added; MPO accepted as JPEG; attachment share 43 % with a 12 % system slot; earlier attachments and later online models stated.
- 2026-11-24: Finalised by /verify-plan --headless — implementation confirmed the decision with the plan-time decisions D1–D6 recorded: no filenames or counts in `system_note`; at most 4 photos per request within a 30 % image share, 1568 px cloud / 1024 px Ollama; EXIF orientation in chat and Library OCR; content sniff with canonical suffix (MPO as JPEG; HEIC/GIF refused); no filing while photo OCR is off; a canonical `images` key on the question only. Text retention with the chat, the chat-purge locking `DELETE`, and the unmeasured image constants were added.
