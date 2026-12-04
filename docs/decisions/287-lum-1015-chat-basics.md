# ADR-287: Chat basics in Lumogis Web — renderer, replacing a question, timeouts
**Status:** Finalised
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1015; cut-off decisions by /create-plan; revised at /review-plan arbitrate R1); finalised by /verify-plan --headless
**Linear:** [LUM-1015](https://linear.app/lumogis/issue/LUM-1015/chat-basics-people-expect-from-chatgpt-and-claude-copy-regenerate-edit)
**Builds on:** ADR 281 (LUM-994, chats saved on the server)
**Plan:** `.cursor/plans/LUM-1015-chat-basics.plan.md`
**Exploration:** `.cursor/explorations/LUM-1015-chat_basics.md`
**Draft mirror:** `.cursor/adrs/LUM-1015-chat_basics.md`

## Context

Lumogis Web's chat lacks the controls people expect from ChatGPT and Claude: copy, regenerate, edit and resend, Retry without a duplicate question, auto-scroll, Esc, tables and highlighted code, and sources that open the document. Three constraints shaped the choice:

- **Bundle.** The PWA bundle is close to its budget: all JS ≤ 400 KB gzip, counted across every chunk, and about 45 KB was left at the last measured build.
- **CSP.** `script-src 'self'` rules out eval and WebAssembly. The CSP must not change.
- **One writer.** Regenerate and edit change saved history, which ADR 281 puts behind a single writer (`begin_turn` / `finish_turn`), a per-chat `seq` and a stale-view guard (`after_message_id`). LUM-1014 will later add branches (`parent_message_id` beside `seq`).

## Decision

**Answers are rendered from `marked`'s lexer tokens by Lumogis's own React renderer, with `lowlight` for code: **6** highlight.js languages (JavaScript with TypeScript aliases, Python, bash, JSON, SQL, YAML), each a lazy chunk.** No HTML is ever created from an answer: `html` tokens render as text, links open only for `http(s)`, and headings stay bold paragraphs.

**Regenerate, edit and resend, and Retry of a saved question are one operation:** `POST /api/v1/chat/completions` takes an optional `replaces_message_id` naming a saved user message. Inside `begin_turn`, under the existing row lock and after the stale check, Core deletes that message and every later row and then saves the new question and the reserved answer as usual. The existing delete trigger keeps the counts. A fresh `streaming` answer refuses the replace with 409 `answer_in_progress`.

**While Core waits for the model it sends an SSE comment heartbeat every 15 s.** Once the response headers have arrived, the Web gives up after 45 s with no bytes. Before the headers arrive (Core runs retrieval and `begin_turn` and sends no heartbeat yet), it waits up to 120 s. A slow model is ended by Core's own model timeout and saved as an error.

**An answer that hit the model's length limit is saved as `complete` with a separate boolean `web_messages.cut_off`**, not as a fifth status, so an older Core image after `make rollback` still reads every row. The loop yields a `cut_off` stream event on a `length` end. Both chat routes then end the stream with `finish_reason: "length"`, including the OpenAI-compatible `/v1/chat/completions`, which always said `"stop"` before. **Continue** is a normal new turn whose question is `Continue`, not an append to the cut-off row (that would be a second write path, as rejected for regenerate).

**A replace is refused only while this Core process is still writing the latest answer.** Core tracks live answers in memory; it runs as one process (LUM-832), so an answer orphaned by a restart never blocks a replace. A replace is streaming-only: with `stream: false`, `begin_turn` would commit the delete before the model ran.

**Citations gain `document_id` (null when the caller can no longer see the document) and a short `snippet`.** At stream time the id is resolved on the cited chunk's exact `(file_path, scope, owner)`, because `file_path` alone is not unique across members. The owner comes from the Qdrant payload and is never sent or stored. The id and snippet are saved with the answer. On every read the id is re-checked for that reader under `visible_filter`, so a stored id never grants access, and the snippet is dropped whenever the id is null.

## Alternatives Considered

Full detail: `.cursor/explorations/LUM-1015-chat_basics.md`.

- **react-markdown + remark-gfm (+ rehype-highlight):** 49 KB gzip without highlighting and 102 KB with it (measured 2026-11-24), against about 45 KB headroom.
- **Streamdown + Shiki:** contains react-markdown, and Shiki's WASM engine would need `'wasm-unsafe-eval'` in the CSP.
- **Extending the hand-rolled parser:** not maintained, and fragile at nested lists and tables.
- **marked-react:** every element would be overridden anyway, and it has an HTML path to audit.
- **marked.parse / markdown-it + DOMPurify + innerHTML:** creates HTML from model output.
- **A truncate endpoint followed by a normal send:** not atomic, and a second writer.
- **Dedicated regenerate and edit streaming endpoints:** duplicate the chat pipeline.
- **Regenerate by rewriting the last answer row in place:** a second write path that does not cover edit and gives LUM-1014 nothing to branch on.
- **A single client-side timeout:** no value both allows a 3B model's minutes-long first token on CPU and reports a dead connection quickly.

## Consequences

**Easier**
- One server path for three controls. The stale-view guard, idempotent `user_message_id`, `status`, member scope and summaries need no new code.
- LUM-1014 turns "replace" into "add a sibling" by changing one step of `begin_turn`, not the wire contract or the Web controls.
- Tables, nested lists, blockquotes and highlighted code with no CSP change. The highlight colours follow the design tokens (class names, no inline styles).
- A dead connection is reported in 45 s, while a small home computer keeps the minutes a local model needs.

**Harder / changed**
- Until LUM-1014 ships, regenerate and edit **discard** the replaced question, its answer and everything after it, **at send time**: Regenerate then Stop (or a model error) leaves no earlier answer. Deleting only on completion was rejected, because it needs a second write path and leaves a duplicate question on Stop. Memory forgets the deleted rows at the next quiet-period summary (up to 30 minutes later, as for any change; ADR 281); names already extracted stay in Memory.
- Regenerate, edit, Retry and Continue re-run the tool loop with the same per-call Ask/Do check as a new question. In Do mode a write tool can run again. No per-answer guard exists until answers record their tool steps (LUM-1013).
- The all-JS budget is nearly spent: the build measured 397.0 of 400 KB gzip (entry 378.8 KB) after this change. The next dependency of any size needs a budget decision.
- `lowlight`'s package entry re-exports every highlight.js grammar (about 190, +290 KB gzip, because CommonJS highlight.js does not tree-shake). `vite.config.ts` aliases `lowlight` to `lowlight/lib/index.js`; removing that alias breaks the budget.
- Lumogis owns a ~150-line token walker in place of its ~150-line parser. The parsing itself is now maintained upstream.
- Unlabelled or unlisted languages show as plain code (no auto-detection).
- `DocumentCitationDTO` grows two fields. The documents lookup runs per citation set on every stream and every saved-chat read.

**Future work must know**
- `replaces_message_id` names a **user** message. Never name an assistant row; there is no editing of answers.
- HTML, math and diagrams in answers need a new decision. Do not add `rehype-raw`, `dangerouslySetInnerHTML` or Shiki-WASM under this ADR.
- The heartbeat is an SSE comment line. Clients must count raw bytes as activity, not only `data:` events.
- The chat's error copy lives in one function (`humaniseChatError` / `humaniseStreamError`) so LUM-1016's shared formatter can absorb it.

## Revisit conditions

- If `cycle/2`'s measured headroom cannot hold the renderer even with 6 languages, revisit A1 together with a budget change.
- If household feedback asks for math or diagrams, revisit the renderer and budget together.
- If LUM-1014 ships branches, the delete in `begin_turn` step 4c becomes a sibling. The field name stays.
- If Core starts reading history from `web_messages` instead of trusting the browser (ADR 281 follow-up), the client's cut-before rule in `buildWireMessages` becomes redundant and can go.
- If a CPU-only run shows the 45 s idle timeout firing during a legitimate wait (e.g. a tool step without a heartbeat), widen the heartbeat's coverage before raising the timeout.

## Implementation notes (verify-plan 2026-11-24)

- **Languages:** 10 languages put all JS at 400.9 KB, so the plan's pre-approved 6-language fallback shipped. Other fence languages show as plain code.
- **Citation key:** `DocumentCitation` also carries an internal `scope` beside `owner_user_id`, which the `(file_path, scope, owner)` key needs. Neither reaches a DTO, the SSE or a saved ref.
- **Title:** replacing the first question of a chat re-derives the automatic title from the new question.
- **Failed replace in the Web:** with no answer, or a 5xx (Core may have committed the delete before failing), the page refetches before deciding whether to reopen the edit box. Only a 4xx is read as "rolled back".

## Status history
- 2026-11-24: Draft created by /explore (headless, LUM-1015)
- 2026-11-24: Revised during /review-plan --arbitrate R1. Recorded the cut-off decisions (boolean column, `finish_reason: "length"` on both routes, Continue as a turn) and the 120 s pre-header limit. Citations now resolve on the owner, not the path alone, with the stored id re-checked per reader. Live-answer tracking for `answer_in_progress`. Replace is streaming-only. The send-time delete and tool re-run consequences are now stated. Reason: the critique found these decisions only in the plan (D2-1) and a path collision across members (D3-1).
- 2026-11-24: Finalised by /verify-plan --headless — implementation confirmed the decision, with the deviations in *Implementation notes* (6 languages, the lowlight alias, internal `scope`, title re-derived).
