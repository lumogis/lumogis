// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * Test double for Core's saved-chat routes (LUM-994), for the Chat page tests.
 *
 * It fails the way Core fails (read `orchestrator/routes/api_v1/chat.py`,
 * `conversations.py` and `services/conversations.begin_turn`): a deleted chat is a 404
 * `conversation_not_found`, an `after_message_id` that is not the latest saved message is
 * a 409 `stale_history`, a repeated `user_message_id` is a 409 `duplicate_message_id`, the
 * question and an empty `streaming` answer row are saved BEFORE the first chunk, the seed
 * is saved first on a chat with no messages, and the answer row is finished only after the
 * stream ends (`complete`) or the client goes away (`stopped`, driven by the test through
 * `finalize`, because Core's finaliser runs after the disconnect, not at it).
 *
 * What it does not do, on purpose: order, paging, titles and summary timing are proven in
 * pytest; this double only has to hand the page a consistent saved chat.
 */
import type { ChatProposal, ChatRoute, MessageStep } from "../../src/api/chat";
import type { MessageAttachment } from "../../src/api/chatAttachments";
import type { ConversationDetail, ConversationMessage } from "../../src/api/conversations";

export const CORE_NOW = "2026-11-23T10:00:00Z";

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export interface FakeChat {
  title: string;
  summary: string;
  model: string | null;
  isOwner: boolean;
  readOnly: boolean;
  /** LUM-1047: the chat offers "Share with household". */
  canShare?: boolean;
  /** LUM-1040: the project the chat is filed in (the owner's detail carries it). */
  projectId?: string | null;
  /** Off the chat list; Core clears it when a question is saved. */
  archived?: boolean;
  messages: ConversationMessage[];
}

export interface Answer {
  /** Streamed as `delta.content`, one chunk each. */
  chunks: string[];
  /** Citations on the first chunk (`lumogis.context_citations`). */
  citations?: Array<{
    chunk_index: number | null;
    file_path: string;
    score: number;
    score_kind: string;
    document_id?: number | null;
    snippet?: string | null;
  }>;
  /** LUM-1017: what the model got of each attached file (`lumogis.attachments`, first chunk). */
  attachments?: Array<{ attachment_id: string; image_sent: boolean; text: "whole" | "partial" | "none" }>;
  /** LUM-56: the pages whose text reached the model (`lumogis.web_sources`, first chunk). */
  webSources?: Array<{ url: string; title: string; host: string }>;
  /** `length`: the model hit its limit (`finish_reason: "length"`); the row is saved `cut_off`. */
  finish?: "stop" | "length";
  /**
   * `close` (default): the stream ends and the row is finished `complete`.
   * `hold`: the stream stays open until the client aborts; the row stays `streaming` until `finalize`.
   * `cut`: the stream errors after the first chunks (a dropped connection); the row stays `streaming` until `finalize`.
   */
  mode?: "close" | "hold" | "cut";
  /** LUM-1013: pieces of thinking, sent as `lumogis.thinking` before the text (and saved on the row). */
  thinking?: string[];
  /** LUM-1013: steps sent as `lumogis.step` before the text (and saved on the row). */
  steps?: MessageStep[];
  /** LUM-1013: `lumogis.context` on the first chunk. */
  context?: { history_dropped: number; history_share: number };
  /** LUM-1013: the model Core saves on the answer row (it may differ from the one asked for). */
  model?: string;
  /** LUM-1198: the model name the stream's chunks carry; "m" when not set. */
  streamModel?: string;
  /** LUM-1127: `lumogis.route` on the first chunk; saved on the row without its reasons. */
  route?: ChatRoute;
  /** LUM-1143: `lumogis.reminder` on the first chunk, from Core's own answer; never saved. */
  reminder?: Record<string, unknown>;
  /** LUM-1212: `lumogis.proposal` on its own chunk before the text; saved on the answer row. */
  proposal?: ChatProposal;
  /** LUM-1188: the model fails after the chunks: a flagged chunk, and the row is saved `error`. */
  modelError?: string;
}

export function savedMessage(
  seq: number,
  role: ConversationMessage["role"],
  content: string,
  over: Partial<ConversationMessage> = {},
): ConversationMessage {
  return {
    message_id: `00000000-0000-4000-8000-${String(seq).padStart(12, "0")}`,
    seq,
    role,
    content,
    status: "complete",
    created_at: CORE_NOW,
    model: null,
    source_refs: null,
    ...over,
  };
}

let idCounter = 1000;
function newId(): string {
  idCounter += 1;
  return `00000000-0000-4000-9000-${String(idCounter).padStart(12, "0")}`;
}

export class FakeChatCore {
  chats = new Map<string, FakeChat>();
  deleted = new Set<string>();
  /** Every chat-completions body, parsed. */
  chatBodies: Array<Record<string, unknown>> = [];
  /** LUM-1017: filenames of attachments the page may name in `attachment_ids`, by id. */
  attachmentNames: Record<string, string> = {};
  /** Files bound to a saved question, by id (a resend names the same ones again). */
  boundAttachments = new Map<string, MessageAttachment>();
  summarised: string[] = [];
  continues: string[] = [];
  /** LUM-1013: the bodies of `…/continue` requests, in order. */
  continueBodies: Array<Record<string, unknown>> = [];
  /** LUM-1013: what `…/summarise` answers (the real route answers 202 only for `queued`). */
  summariseStatus: "queued" | "up_to_date" | "pending" | "empty" | "unavailable" = "queued";
  /** LUM-1013: answer `…/continue` with this status and body instead of the seed. */
  continueRefusal: { status: number; body: unknown } | null = null;
  detailGets: string[] = [];
  /** Requests for the "mine" list (or the old unsectioned list). */
  listGets = 0;
  /** LUM-1048: requests for the "Shared with the household" list. */
  householdGets = 0;
  /** LUM-1048: what `section=household` answers. */
  householdRows: Array<Record<string, unknown>> = [];
  /** Requests of the legacy upload (PUT /conversations/{id}, POST …/messages), in order. */
  legacy: Array<{ method: string; path: string; body: Record<string, unknown> }> = [];
  answer: Answer = { chunks: ["ok"] };
  /** What the detail route answers; `stale` reads as an empty chat (a refetch that has not caught up). */
  detailMode: "ok" | "stale" | "hang" | { status: number } = "ok";
  /** The chat list; defaults to the chats in `chats`. */
  listRows: Array<Record<string, unknown>> | null = null;
  continueSeed: Array<{ role: string; content: string }> = [];
  /** The `replaces_message_id` of each replace Core accepted. */
  replaced: string[] = [];
  /** The body of every archive or bring-back request. */
  archiveCalls: Array<Record<string, unknown>> = [];
  /** Answer the next replace with this 409 code (e.g. `answer_in_progress`), once. */
  refuseReplace: string | null = null;
  /** LUM-1047: every rating request, in order (`rating` is null for a DELETE). */
  ratingCalls: Array<{ method: string; messageId: string; rating: string | null }> = [];
  /** LUM-1047: answer rating requests with this status instead of saving them. */
  ratingFailure: number | null = null;

  addChat(id: string, over: Partial<FakeChat> = {}): FakeChat {
    const chat: FakeChat = {
      title: "A chat",
      summary: "",
      model: null,
      isOwner: true,
      readOnly: false,
      messages: [],
      ...over,
    };
    this.chats.set(id, chat);
    return chat;
  }

  /** What Core's finaliser does after a disconnect: finish the streaming row. */
  finalize(conversationId: string, status: ConversationMessage["status"], content: string): void {
    const chat = this.chats.get(conversationId);
    const row = chat?.messages.filter((m) => m.role === "assistant" && m.status === "streaming").pop();
    if (row) {
      row.status = status;
      row.content = content;
    }
  }

  detail(id: string): ConversationDetail {
    const chat = this.chats.get(id)!;
    return {
      conversation_id: id,
      title: chat.title,
      summary: chat.summary,
      topics: [],
      entities: [],
      ended_at: CORE_NOW,
      scope: "personal",
      messages: this.detailMode === "stale" ? [] : chat.messages.map((m) => ({ ...m })),
      model: chat.model,
      read_only: chat.readOnly,
      share_status: chat.readOnly ? "shared" : "personal",
      is_owner: chat.isOwner,
      can_share: chat.canShare === true,
      shared_summary: chat.readOnly ? chat.summary : null,
      project_id: chat.projectId ?? null,
      archived: chat.archived === true,
    };
  }

  /** Answer a request for `/api/v1/conversations*` or the chat route; `undefined` when it is not one of those. */
  handle(url: URL, init?: RequestInit): Response | Promise<Response> | undefined {
    const method = init?.method ?? "GET";
    const path = url.pathname;
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : {};

    if (path === "/api/v1/chat/completions") return this.chatTurn(body, init);

    const rate = /^\/api\/v1\/conversations\/([^/]+)\/messages\/([^/]+)\/rating$/.exec(path);
    if (rate !== null) return this.rate(rate[1]!, rate[2]!, method, body);

    const m = /^\/api\/v1\/conversations(?:\/([^/]+)(?:\/(summarise|continue|messages))?)?$/.exec(path);
    if (m === null) return undefined;
    const [, id, sub] = m;

    if (id === undefined) {
      if (method !== "GET") return undefined;
      const section = url.searchParams.get("section");
      if (section === "household") {
        this.householdGets += 1;
        return json(200, { conversations: this.householdRows, next_cursor: null });
      }
      this.listGets += 1;
      const own =
        this.listRows ??
        [...this.chats.entries()]
          .filter(([cid, c]) => !this.deleted.has(cid) && c.messages.length > 0)
          .map(([cid, c]) => ({
            conversation_id: cid,
            title: c.title,
            summary: c.summary,
            ended_at: CORE_NOW,
            scope: "personal",
            message_count: c.messages.length,
            is_owner: c.isOwner,
          }));
      const rows = section === "mine" ? own : [...own, ...this.householdRows];
      return json(200, { conversations: rows, next_cursor: null });
    }

    if (sub === "summarise") {
      this.summarised.push(id);
      return json(this.summariseStatus === "queued" ? 202 : 200, { status: this.summariseStatus });
    }
    if (sub === "continue") {
      this.continues.push(id);
      this.continueBodies.push(body);
      if (this.continueRefusal !== null) return json(this.continueRefusal.status, this.continueRefusal.body);
      return json(200, { seed_messages: this.continueSeed, conversation_id: null });
    }
    const archivedChat = method === "PUT" && typeof body.archived === "boolean" ? this.chats.get(id) : undefined;
    if (archivedChat !== undefined) {
      this.archiveCalls.push(body);
      archivedChat.archived = body.archived as boolean;
      return json(200, {});
    }
    if (sub === "messages" || method === "PUT") {
      this.legacy.push({ method, path, body });
      return json(200, {});
    }
    if (method === "DELETE") {
      this.deleted.add(id);
      this.chats.delete(id);
      return json(200, { deleted: true, conversation_id: id, partial: false });
    }
    if (method === "GET") {
      this.detailGets.push(id);
      if (this.detailMode === "hang") return new Promise<Response>(() => undefined);
      if (typeof this.detailMode === "object") return json(this.detailMode.status, { detail: "boom" });
      if (this.deleted.has(id) || !this.chats.has(id)) return json(404, { detail: { error: "conversation_not_found" } });
      return json(200, this.detail(id));
    }
    return undefined;
  }

  /** LUM-1047: `PUT` / `DELETE …/messages/{id}/rating`; the rating rides on the stored message. */
  private rate(chatId: string, messageId: string, method: string, body: Record<string, unknown>): Response {
    const rating = method === "DELETE" ? null : String(body.rating);
    this.ratingCalls.push({ method, messageId, rating });
    if (this.ratingFailure !== null) return json(this.ratingFailure, { detail: { error: "conversation_store_unavailable" } });
    const row = this.chats.get(chatId)?.messages.find((x) => x.message_id === messageId);
    if (row === undefined) return json(404, { detail: { error: "message_not_found" } });
    row.rating = rating as "up" | "down" | null;
    if (method === "DELETE") return new Response(null, { status: 204 });
    return json(200, { message_id: messageId, rating });
  }

  private chatTurn(body: Record<string, unknown>, init?: RequestInit): Response {
    this.chatBodies.push(body);
    const id = body.conversation_id as string | undefined;
    if (id === undefined) {
      return this.stream(null, [], this.answer, init);
    }
    if (this.deleted.has(id)) return json(404, { detail: { error: "conversation_not_found" } });
    let chat = this.chats.get(id);
    const after = body.after_message_id as string | null | undefined;
    if (after !== null && after !== undefined) {
      const last = chat?.messages[chat.messages.length - 1]?.message_id;
      if (last !== after) return json(409, { detail: { error: "stale_history" } });
    }
    const userId = body.user_message_id as string;
    if (chat?.messages.some((x) => x.message_id === userId)) return json(409, { detail: { error: "duplicate_message_id" } });
    // begin_turn binds the files after it saved the question, so a file already sent is refused last.
    const sent = (chat?.messages ?? []).flatMap((x) => x.attachments ?? []).map((a) => a.attachment_id);
    const taken = ((body.attachment_ids as string[] | undefined) ?? []).filter((aid) => sent.includes(aid));
    if (taken.length > 0 && !body.replaces_message_id) {
      return json(409, { detail: { error: "attachment_already_sent", attachment_ids: taken } });
    }
    chat ??= this.addChat(id, { title: "New chat" });
    const wire = body.messages as Array<{ role: ConversationMessage["role"]; content: string }>;
    // begin_turn 4b/4c: the target must be a user message of this chat; it and every later row go.
    const replaces = body.replaces_message_id as string | undefined;
    if (replaces !== undefined && replaces !== null) {
      if (this.refuseReplace !== null) {
        const code = this.refuseReplace;
        this.refuseReplace = null;
        return json(409, { detail: { error: code } });
      }
      const target = chat.messages.find((x) => x.message_id === replaces);
      if (target === undefined || target.role !== "user") return json(404, { detail: { error: "message_not_found" } });
      // Files already on the questions that go (a resend names them again).
      for (const m of chat.messages) for (const a of m.attachments ?? []) this.boundAttachments.set(a.attachment_id, a);
      chat.messages = chat.messages.filter((x) => x.seq < target.seq);
      this.replaced.push(replaces);
    } else if (chat.messages.length === 0) {
      // The seed rule: a chat with no messages saves every message before the question first.
      for (const m of wire.slice(0, -1)) {
        chat.messages.push(savedMessage(chat.messages.length + 1, m.role, m.content, { message_id: newId() }));
      }
    }
    const question = wire[wire.length - 1]!;
    // LUM-1017: Core binds the named files to the saved question, which then lists them.
    const attachmentIds = (body.attachment_ids as string[] | undefined) ?? [];
    const bound = attachmentIds.map(
      (aid): MessageAttachment =>
        this.boundAttachments.get(aid) ?? {
          attachment_id: aid,
          filename: this.attachmentNames[aid] ?? aid,
          kind: "document",
          document_id: null,
          library: "filing",
        },
    );
    chat.messages.push(
      savedMessage(chat.messages.length + 1, "user", question.content, {
        message_id: userId,
        ...(bound.length > 0 ? { attachments: bound } : {}),
      }),
    );
    const assistantId = newId();
    chat.messages.push(
      savedMessage(chat.messages.length + 1, "assistant", "", { message_id: assistantId, status: "streaming" }),
    );
    chat.model = body.model as string;
    chat.archived = false;
    return this.stream(id, [userId, assistantId], this.answer, init);
  }

  private stream(conversationId: string | null, ids: string[], answer: Answer, init?: RequestInit): Response {
    const enc = new TextEncoder();
    const chunk = (delta: string | null, lumogis?: Record<string, unknown>) =>
      `data: ${JSON.stringify({
        id: "chatcmpl-lumogis",
        object: "chat.completion.chunk",
        created: 1,
        model: answer.streamModel ?? "m",
        choices: [{ index: 0, delta: delta === null ? { role: "assistant" } : { content: delta }, finish_reason: null }],
        ...(lumogis ? { lumogis } : {}),
      })}\n\n`;
    const first: Record<string, unknown> = {};
    if (conversationId !== null) {
      first.conversation = { conversation_id: conversationId, user_message_id: ids[0], assistant_message_id: ids[1] };
    }
    if (answer.citations) first.context_citations = answer.citations;
    if (answer.attachments) first.attachments = answer.attachments;
    if (answer.webSources) first.web_sources = answer.webSources;
    if (answer.context) first.context = answer.context;
    if (answer.route) first.route = answer.route;
    if (answer.reminder) first.reminder = answer.reminder;
    const mode = answer.mode ?? "close";
    const text = answer.chunks.join("");
    const body = new ReadableStream<Uint8Array>({
      start: (controller) => {
        controller.enqueue(enc.encode(chunk(null, Object.keys(first).length > 0 ? first : undefined)));
        const extra = (lumogis: Record<string, unknown>): string =>
          `data: ${JSON.stringify({
            id: "chatcmpl-lumogis",
            object: "chat.completion.chunk",
            created: 1,
            model: answer.streamModel ?? "m",
            choices: [{ index: 0, delta: {}, finish_reason: null }],
            lumogis,
          })}\n\n`;
        for (const st of answer.steps ?? []) controller.enqueue(enc.encode(extra({ step: st })));
        for (const t of answer.thinking ?? []) controller.enqueue(enc.encode(extra({ thinking: t })));
        if (answer.proposal) controller.enqueue(enc.encode(extra({ proposal: answer.proposal })));
        for (const c of answer.chunks) controller.enqueue(enc.encode(chunk(c)));
        if (answer.modelError !== undefined) controller.enqueue(enc.encode(chunk(answer.modelError, { error: true })));
        if (mode === "close") {
          if (answer.finish === "length") {
            controller.enqueue(
              enc.encode(
                `data: ${JSON.stringify({
                  id: "chatcmpl-lumogis",
                  object: "chat.completion.chunk",
                  created: 1,
                  model: answer.streamModel ?? "m",
                  choices: [{ index: 0, delta: {}, finish_reason: "length" }],
                })}\n\n`,
              ),
            );
          }
          controller.enqueue(enc.encode("data: [DONE]\n\n"));
          controller.close();
          if (conversationId !== null) {
            if (answer.modelError === undefined) this.finalize(conversationId, "complete", text);
            else this.finalize(conversationId, "error", text + answer.modelError);
            const saved = this.chats.get(conversationId)?.messages.filter((m) => m.role === "assistant").pop();
            if (saved && answer.thinking) saved.thinking = answer.thinking.join("");
            if (saved && answer.steps) saved.steps = answer.steps;
            if (saved && answer.proposal) saved.proposal = answer.proposal;
            if (saved && answer.model) saved.model = answer.model;
            if (saved && answer.route) saved.route = { ...answer.route, reasons: [] };
            if (answer.finish === "length") {
              const row = this.chats.get(conversationId)?.messages.filter((m) => m.role === "assistant").pop();
              if (row) row.cut_off = true;
            }
          }
          return;
        }
        if (mode === "cut") {
          // A dropped connection: the chunks already sent arrive, then the read fails.
          setTimeout(() => controller.error(new Error("network error")), 20);
          return;
        }
        // hold: open until the client goes away.
        const onAbort = (): void => {
          try {
            const err = new Error("aborted");
            err.name = "AbortError";
            controller.error(err);
          } catch {
            /* already errored */
          }
        };
        if (init?.signal) {
          if (init.signal.aborted) onAbort();
          else init.signal.addEventListener("abort", onAbort, { once: true });
        }
      },
    });
    return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }
}
