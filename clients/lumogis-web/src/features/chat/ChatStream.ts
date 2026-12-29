// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Streaming chat-completion parser (parent plan §"Phase 1 Pass 1.2 item 7").
//
// Consumes an HTTP response body that follows the OpenAI SSE chat-chunk wire
// format (`routes/chat.py::stream_completion`) and turns it into a sequence of
// callback-driven events the React UI can render incrementally:
//
//  * `onDelta(text)`           — every non-empty `delta.content` substring
//  * `onModelError(text)`      — the sentence of a failed model, `lumogis.error` (LUM-1188)
//  * `onStatus(status)`        — transient `lumogis.status` (not answer text)
//  * `onConversation(meta)`    — the saved turn's ids, on the first chunk (LUM-994)
//  * `onAttachments(list)`     — what the model got of each attached file (LUM-1017)
//  * `onThinking(text)`        — a piece of the model's thinking (LUM-1013); never answer text
//  * `onStep(step)`            — one step the answer took (LUM-1013)
//  * `onActionStarted()`       — an action that may write is starting (LUM-1191)
//  * `onContext(fit)`          — how full the chat's history is, first chunk (LUM-1013)
//  * `onRoute(route)`          — where the answer is made, first chunk (LUM-878)
//  * `onWebSources(sources)`   — the web pages whose text reached the model, first chunk (LUM-56)
//  * `onEntries(refs)`         — names of entries in the finished answer, last chunk (LUM-1037)
//  * `onFacts(facts)`          — the facts the finished answer used (LUM-1222)
//  * `onReminder(card)`        — the card under Core's own answer about reminders (LUM-1143)
//  * `onProposal(card)`        — something prepared that waits for a press (LUM-1212)
//  * `onFinish(reason)`        — when `choices[0].finish_reason` is non-null
//  * `onError(message)`        — JSON parse failures, abort, transport errors
//  * `onDone()`                — terminal `[DONE]` sentinel
//  * `onActivity()`            — any bytes at all, heartbeat comments included
//
// Reuses `consumeEvents` from `src/api/sse.ts` so the W3C SSE protocol parsing
// (CRLF tolerance, comment lines, multi-line `data:`, etc.) is shared with the
// approvals SSE client (parent plan Pass 1.4) and any future SSE consumer.
//
// Why a callback model rather than an async-iterator: streaming chat needs to
// fan deltas to React state synchronously inside `useReducer` so the assistant
// bubble grows in real time. Async iterators would force every delta through
// an extra microtask and break the visual flow.
//
// The parser deliberately does NOT call `client.fetch()` itself — the caller
// (`ChatPage`) owns the AbortController and the request lifecycle so it can
// be cancelled with the user's "Stop" button without the parser holding state.

import { consumeEvents } from "../../api/sse";
import type { ChatAttachmentTurnInfo } from "../../api/chatAttachments";
import type { UsedFact } from "../../api/facts";
import type {
  ChatCompletionChunk,
  ChatProposal,
  ChatReminderCard,
  ChatRoute,
  DocumentCitationDTO,
  EntryRef,
  LumogisContextFit,
  LumogisConversationMeta,
  LumogisStreamStatus,
  MessageStep,
  WebSource,
} from "../../api/chat";

export type ChatFinishReason = "stop" | "length";

export interface ChatStreamHandlers {
  onDelta(text: string): void;
  /**
   * LUM-1188: the model failed; `text` is Core's sentence about it (`lumogis.error`), not answer
   * text. Without this handler the sentence goes to `onDelta`, like any other text.
   */
  onModelError?(text: string): void;
  onFinish?(reason: ChatFinishReason): void;
  onError?(message: string): void;
  onDone?(): void;
  onContextCitations?(citations: DocumentCitationDTO[]): void;
  onStatus?(status: LumogisStreamStatus): void;
  /** The ids Core gave a saved turn (LUM-994). Never called for a turn sent without `conversation_id`. */
  onConversation?(meta: LumogisConversationMeta): void;
  /** What the model got of each file attached to this turn (LUM-1017); first chunk only. */
  onAttachments?(list: ChatAttachmentTurnInfo[]): void;
  /**
   * LUM-1013: the model that is answering, from the first chunk's `model`. Core sends the
   * model it resolved (a privacy fallback included), which can differ from the one asked for.
   */
  onModel?(model: string): void;
  /** LUM-1013: a piece of the model's thinking. Kept out of `onDelta`: it is not the answer. */
  onThinking?(text: string): void;
  /** LUM-1013: one step the answer took (documents searched, a tool used). */
  onStep?(step: MessageStep): void;
  /** LUM-1191: an action that may write is starting; its step comes when it is over. */
  onActionStarted?(): void;
  /** LUM-1013: how full the chat's history is for this model. First chunk of a turn only. */
  onContext?(fit: LumogisContextFit): void;
  /** LUM-878: where this answer is made (on this computer or online). First chunk only. */
  onRoute?(route: ChatRoute): void;
  /** LUM-56: the web pages whose text reached the model. First chunk only. */
  onWebSources?(sources: WebSource[]): void;
  /**
   * LUM-1037: the names of entries Core found in the finished answer, on the last model-side
   * chunk of a saved answer. Only places links: a name Core did not send is never linked.
   */
  onEntries?(refs: EntryRef[]): void;
  /** LUM-1222: the facts the answer used, before the last chunk. */
  onFacts?(facts: UsedFact[]): void;
  /** LUM-1143: the reminder card under Core's own answer. First chunk only. */
  onReminder?(card: ChatReminderCard): void;
  /** LUM-1212: the card of something prepared and not done. */
  onProposal?(proposal: ChatProposal): void;
  /**
   * Bytes arrived (LUM-1015): called for every non-empty read, heartbeat comment
   * chunks (`: ping`) included, before parsing. Feeds the idle watchdog.
   */
  onActivity?(): void;
}

function isConversationMeta(v: unknown): v is LumogisConversationMeta {
  if (v === null || typeof v !== "object") return false;
  const m = v as Record<string, unknown>;
  return (
    typeof m.conversation_id === "string" &&
    typeof m.user_message_id === "string" &&
    typeof m.assistant_message_id === "string"
  );
}

function isStep(v: unknown): v is MessageStep {
  if (v === null || typeof v !== "object") return false;
  const s = v as Record<string, unknown>;
  if (!((s.kind === "documents" || s.kind === "tool" || s.kind === "web") && typeof s.label === "string")) return false;
  // LUM-1112: a malformed picture list is dropped; the step itself stays.
  if (s.pictures != null && !(Array.isArray(s.pictures) && s.pictures.every(isStepPicture))) delete s.pictures;
  return true;
}

function isStepPicture(v: unknown): boolean {
  if (v === null || typeof v !== "object") return false;
  const p = v as Record<string, unknown>;
  return (
    typeof p.event_id === "string" &&
    typeof p.caption === "string" &&
    typeof p.person === "boolean" &&
    typeof p.at === "number"
  );
}

/** LUM-878: a route the page can show; anything else is ignored (an older or newer Core). */
export function isChatRoute(v: unknown): v is ChatRoute {
  if (v === null || typeof v !== "object") return false;
  const r = v as Record<string, unknown>;
  return (
    (r.path === "local" || r.path === "cloud" || r.path === "cleaned") &&
    typeof r.auto === "boolean" &&
    typeof r.model === "string" &&
    Array.isArray(r.reasons) &&
    r.reasons.every((x) => typeof x === "string") &&
    typeof r.kept_local_sent === "boolean"
  );
}

function isWebSource(v: unknown): v is WebSource {
  if (v === null || typeof v !== "object") return false;
  const w = v as Record<string, unknown>;
  return typeof w.url === "string" && w.url !== "" && typeof w.title === "string" && typeof w.host === "string";
}

function isEntryRef(v: unknown): v is EntryRef {
  if (v === null || typeof v !== "object") return false;
  const r = v as Record<string, unknown>;
  return typeof r.entity_id === "string" && typeof r.text === "string" && r.text !== "";
}

function isUsedFact(v: unknown): v is UsedFact {
  if (v === null || typeof v !== "object") return false;
  const f = v as Record<string, unknown>;
  return (
    typeof f.id === "string" &&
    typeof f.text === "string" &&
    typeof f.mine === "boolean" &&
    (f.shared_by == null || typeof f.shared_by === "string")
  );
}

/** LUM-1143: a card the page can show; anything else is ignored (an older or newer Core). */
function isReminderCard(v: unknown): v is ChatReminderCard {
  if (v === null || typeof v !== "object") return false;
  const c = v as Record<string, unknown>;
  if (c.kind === "list") return true;
  return (
    c.kind === "draft" &&
    ["id", "text", "date", "time", "repeat", "timezone", "when"].every((k) => typeof c[k] === "string") &&
    typeof c.every === "number" &&
    Array.isArray(c.weekdays) &&
    typeof c.unsure === "boolean"
  );
}

const isStrings = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === "string");

/** LUM-1212: a prepared card the page can show; anything else is ignored. */
function isProposal(v: unknown): v is ChatProposal {
  if (v === null || typeof v !== "object") return false;
  const c = v as Record<string, unknown>;
  const source = c.source as Record<string, unknown> | null | undefined;
  if (typeof source?.kind !== "string" || typeof source.title !== "string") return false;
  if (c.state !== "open" && c.state !== "done") return false;
  if (c.kind === "reminder") return isReminderCard(c.draft) && c.draft.kind === "draft";
  if (c.kind === "list") {
    // Everything found may be there already: then only `maybe` has items.
    const maybe = c.maybe ?? [];
    return (
      isStrings(c.items) &&
      isStrings(maybe) &&
      c.items.length + maybe.length > 0 &&
      isStrings(c.left_out) &&
      Array.isArray(c.lists) &&
      c.lists.every((l) => typeof l?.id === "string" && typeof l?.name === "string")
    );
  }
  if (c.kind === "automation") {
    const automation = c.automation as Record<string, unknown> | null | undefined;
    const lines = c.lines as Record<string, unknown> | null | undefined;
    return (
      typeof c.id === "string" &&
      typeof automation?.start === "object" &&
      automation.start !== null &&
      isStrings(automation.weekdays) &&
      Array.isArray(automation.actions) &&
      typeof lines?.when === "string" &&
      isStrings(lines.does) &&
      lines.does.length > 0
    );
  }
  return (
    c.kind === "note" &&
    typeof c.id === "string" &&
    typeof c.title === "string" &&
    typeof c.text === "string" &&
    typeof c.lines_dropped === "number"
  );
}

function isContextFit(v: unknown): v is LumogisContextFit {
  if (v === null || typeof v !== "object") return false;
  const c = v as Record<string, unknown>;
  return (
    typeof c.history_dropped === "number" &&
    Number.isFinite(c.history_dropped) &&
    typeof c.history_share === "number" &&
    Number.isFinite(c.history_share)
  );
}

/**
 * Drive a chat-completion fetch response through the parser. Returns when the
 * stream ends (server closed, `[DONE]` seen, or the caller aborted via the
 * AbortSignal that produced this response).
 *
 * Caller contract:
 *
 *  * `body` MUST be a `ReadableStream<Uint8Array>` (i.e. `Response.body`); we
 *    refuse to consume `null` because that means the server returned an empty
 *    body, which is itself an error condition.
 *  * Aborting the original fetch (so `getReader().read()` rejects with
 *    `AbortError`) ends the stream with a single `onDone()` call and NO
 *    `onError` — abort is a user action, not a failure.
 */
export async function consumeChatStream(
  body: ReadableStream<Uint8Array> | null,
  handlers: ChatStreamHandlers,
): Promise<void> {
  if (body === null) {
    handlers.onError?.("empty_response_body");
    handlers.onDone?.();
    return;
  }

  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let stopped = false;
  let modelReported = false;

  const handleData = (data: string): void => {
    if (stopped) return;
    if (data === "[DONE]") {
      stopped = true;
      handlers.onDone?.();
      return;
    }
    let chunk: ChatCompletionChunk;
    try {
      chunk = JSON.parse(data) as ChatCompletionChunk;
    } catch {
      handlers.onError?.("malformed_chunk");
      return;
    }
    const choice = chunk.choices?.[0];
    if (choice === undefined) return;
    if (!modelReported && typeof chunk.model === "string" && chunk.model.length > 0) {
      modelReported = true;
      handlers.onModel?.(chunk.model);
    }
    if (chunk.lumogis?.context_citations !== undefined) {
      handlers.onContextCitations?.(chunk.lumogis.context_citations);
    }
    if (isConversationMeta(chunk.lumogis?.conversation)) {
      handlers.onConversation?.(chunk.lumogis.conversation);
    }
    if (isReminderCard(chunk.lumogis?.reminder)) {
      handlers.onReminder?.(chunk.lumogis.reminder);
    }
    if (isProposal(chunk.lumogis?.proposal)) {
      handlers.onProposal?.(chunk.lumogis.proposal);
    }
    if (Array.isArray(chunk.lumogis?.attachments)) {
      handlers.onAttachments?.(chunk.lumogis.attachments);
    }
    if (chunk.lumogis?.status !== undefined) {
      handlers.onStatus?.(chunk.lumogis.status);
    }
    const thinking = chunk.lumogis?.thinking;
    if (typeof thinking === "string" && thinking.length > 0) {
      handlers.onThinking?.(thinking);
    }
    if (chunk.lumogis?.action_started === true) {
      handlers.onActionStarted?.();
    }
    if (isStep(chunk.lumogis?.step)) {
      handlers.onStep?.(chunk.lumogis.step);
    }
    if (isContextFit(chunk.lumogis?.context)) {
      handlers.onContext?.(chunk.lumogis.context);
    }
    if (isChatRoute(chunk.lumogis?.route)) {
      handlers.onRoute?.(chunk.lumogis.route);
    }
    if (Array.isArray(chunk.lumogis?.web_sources)) {
      handlers.onWebSources?.(chunk.lumogis.web_sources.filter(isWebSource));
    }
    if (Array.isArray(chunk.lumogis?.entities)) {
      handlers.onEntries?.(chunk.lumogis.entities.filter(isEntryRef));
    }
    if (Array.isArray(chunk.lumogis?.facts)) {
      handlers.onFacts?.(chunk.lumogis.facts.filter(isUsedFact));
    }
    const text = choice.delta?.content;
    if (typeof text === "string" && text.length > 0) {
      if (chunk.lumogis?.error === true && handlers.onModelError !== undefined) handlers.onModelError(text);
      else handlers.onDelta(text);
    }
    const finish = choice.finish_reason;
    if (finish === "stop" || finish === "length") {
      handlers.onFinish?.(finish);
    }
  };

  try {
    while (!stopped) {
      const { value, done } = await reader.read();
      if (done) break;
      if (value !== undefined && value.length > 0) handlers.onActivity?.();
      buffer += decoder.decode(value, { stream: true });
      buffer = consumeEvents(buffer, (msg) => handleData(msg.data));
    }
    if (!stopped) handlers.onDone?.();
  } catch (err) {
    if (isAbort(err)) {
      handlers.onDone?.();
      return;
    }
    handlers.onError?.(toMessage(err));
    handlers.onDone?.();
  }
}

function isAbort(err: unknown): boolean {
  if (err === null || typeof err !== "object") return false;
  const name = (err as { name?: unknown }).name;
  return name === "AbortError";
}

function toMessage(err: unknown): string {
  if (err instanceof Error) return err.message;
  if (typeof err === "string") return err;
  try {
    return JSON.stringify(err);
  } catch {
    return "unknown_stream_error";
  }
}
