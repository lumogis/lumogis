// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pure rules for sending a turn in a saved chat (LUM-994). `ChatPage` holds the
// state and the network; the rules that decide what goes on the wire live here so
// they can be tested without a page.

import type { UsedFact } from "../../api/facts";
import type {
  ChatCompletionRequest,
  ChatMessageDTO,
  ChatProposal,
  ChatReminderCard,
  ChatRoute,
  EntryRef,
  MessageStep,
} from "../../api/chat";
import type { MessageAttachment } from "../../api/chatAttachments";
import type { ConversationDetail, ConversationMessage } from "../../api/conversations";
import type { SourceItem } from "./sourceNames";

/** `ChatCompletionRequest.messages` accepts 1-200 entries (`orchestrator/models/api_v1.py`). */
export const MAX_WIRE_MESSAGES = 200;

/**
 * `unsent`: Core never saved the question (a failure before the first chunk), so Retry
 * resends the same `user_message_id` instead of making a second question (LUM-1015).
 */
export type TurnState = "streaming" | "complete" | "aborted" | "error" | "unsent";

/** The saved question a turn replaces (regenerate, edit, Retry): `seq` comes from saved rows. */
export interface ReplaceTarget {
  messageId: string;
  seq: number;
}

/**
 * A question and its answer as this page is sending them, before Core's saved copy
 * has been read back. It is dropped when a refetch holds its answer with a final status.
 */
export interface InFlightTurn {
  /** The id the page minted for the question (`user_message_id`). */
  userMessageId: string;
  /** Core's id for the answer row; null until the first chunk (`lumogis.conversation`). */
  assistantMessageId: string | null;
  question: string;
  /** The answer text as streamed so far. */
  text: string;
  state: TurnState;
  /** Why a turn that failed outside the model (transport, unreadable chunk) ended. */
  errorDetail?: string;
  /** The documents the answer drew on, from the first chunk. */
  sources: SourceItem[];
  createdAt: number;
  /** The model hit its length limit (`finish_reason: "length"`); the turn is `complete`. */
  cutOff?: boolean;
  /** Set when this turn replaces a saved question and everything after it. */
  replaces?: ReplaceTarget;
  /**
   * LUM-1017: the files and photos on this question, shown as chips at once. Core's saved
   * copy (with the Library link) replaces them when the chat is read back.
   */
  attachments?: MessageAttachment[];
  /** LUM-1013: the model's thinking as streamed so far. Display only; never sent back as history. */
  thinking?: string;
  /** LUM-1013: what the answer did, in order. */
  steps?: MessageStep[];
  /** LUM-1191: an action that may write has started and its round is not over (temporary chat). */
  actionStarted?: boolean;
  /** LUM-1191: left before Core named it, and still looking whether it was saved. */
  looking?: boolean;
  /** LUM-1013: the model this turn asked for; the footer names it. */
  model?: string;
  /** LUM-878: where the answer is made, from the first chunk (`lumogis.route`). */
  route?: ChatRoute;
  /** LUM-1037: names Core found in the finished answer; linked once the answer is final. */
  entryRefs?: EntryRef[];
  /** LUM-1222: the facts the answer used. */
  factRefs?: UsedFact[];
  /** LUM-1143: the reminder card of Core's own answer. Page state only; Core saves no card. */
  reminder?: ChatReminderCard;
  /** LUM-1212: the prepared card, until the saved copy (which holds it too) is read. */
  proposal?: ChatProposal;
  /** LUM-56: this turn was sent with web search on, so it can say "Searching the web…" while it waits. */
  webSearch?: boolean;
  /** LUM-1211: this turn was sent with `stay_home`, so a retry keeps it. */
  stayHome?: boolean;
  /** LUM-48: this turn was sent as deep research, so a retry keeps it. */
  research?: boolean;
}

/** Statuses after which a saved answer will not change. */
export function isFinalStatus(status: ConversationMessage["status"]): boolean {
  return status === "complete" || status === "stopped" || status === "error";
}

/** The chat's messages in the order Core numbered them. */
export function messagesBySeq(detail: ConversationDetail | null | undefined): ConversationMessage[] {
  return [...(detail?.messages ?? [])].sort((a, b) => a.seq - b.seq);
}

/**
 * LUM-1191: a turn stopped before the first chunk has no ids. When the saved chat holds its
 * question, the answer row right after it is this turn's answer. Returns `turns` itself when
 * nothing changes.
 */
export function withSavedIds(turns: InFlightTurn[], detail: ConversationDetail | null | undefined): InFlightTurn[] {
  const rows = messagesBySeq(detail);
  let changed = false;
  const out = turns.map((t) => {
    if (t.assistantMessageId !== null || t.state === "unsent" || t.state === "streaming") return t;
    const at = rows.findIndex((m) => m.message_id === t.userMessageId);
    const answer = at >= 0 ? rows[at + 1] : undefined;
    if (answer?.role !== "assistant") return t;
    changed = true;
    return { ...t, assistantMessageId: answer.message_id };
  });
  return changed ? out : turns;
}

/** LUM-1191: "not sent" turns Core did save (the connection broke afterwards), by question id. */
export function savedAfterAll(turns: readonly InFlightTurn[], detail: ConversationDetail): string[] {
  const saved = new Set(detail.messages.map((m) => m.message_id));
  return turns.filter((t) => t.state === "unsent" && saved.has(t.userMessageId)).map((t) => t.userMessageId);
}

/**
 * LUM-1191: stopped turns Core never had, by question id: a later turn of this page is saved and
 * this one is not. Call it on turns that went through `withSavedIds`.
 */
export function neverSaved(turns: readonly InFlightTurn[], detail: ConversationDetail): string[] {
  const saved = new Set(detail.messages.map((m) => m.message_id));
  return turns
    .filter(
      (t, i) =>
        t.state === "aborted" &&
        t.assistantMessageId === null &&
        !saved.has(t.userMessageId) &&
        turns.slice(i + 1).some((later) => saved.has(later.userMessageId)),
    )
    .map((t) => t.userMessageId);
}

/**
 * `after_message_id` for the next send: the id of the newest message this page
 * knows. When the page holds an in-flight turn that received its ids, that turn's
 * answer row is the chat's newest (a refetch may not have caught up yet, e.g. right
 * after Stop), otherwise the last message of the loaded detail by `seq`. `null` only
 * when the page knows of no saved message (a chat it has not saved yet).
 */
export function afterMessageIdFor(
  detail: ConversationDetail | null | undefined,
  inFlight: InFlightTurn | null | undefined,
): string | null {
  if (inFlight?.assistantMessageId) return inFlight.assistantMessageId;
  const messages = messagesBySeq(detail);
  return messages.length === 0 ? null : messages[messages.length - 1]!.message_id;
}

function usable(content: string): boolean {
  return content.trim().length > 0;
}

/**
 * The messages sent to the model: the saved messages that finished and say
 * something (user, assistant and system rows), the chat's seed while nothing is
 * saved yet, the turns still in flight, then the question. Cut to the last
 * `MAX_WIRE_MESSAGES`, dropping from the front, so a long chat never gets a 422.
 * Core still trims the history to the model's budget.
 */
export function buildWireMessages(args: {
  detail: ConversationDetail | null | undefined;
  turns: readonly InFlightTurn[];
  question: string;
  seed?: readonly ChatMessageDTO[] | null;
  /** A replace: saved rows from this `seq` on are left out, and no in-flight turn is added. */
  replaces?: { seq: number } | null;
}): ChatMessageDTO[] {
  const { detail, question, seed, replaces } = args;
  const turns = replaces ? [] : args.turns;
  const inFlightIds = new Set<string>();
  for (const t of turns) {
    inFlightIds.add(t.userMessageId);
    if (t.assistantMessageId) inFlightIds.add(t.assistantMessageId);
  }
  // Rows a turn in flight stands in for are taken from the turn, not twice.
  const saved = messagesBySeq(detail).filter(
    (m) => !inFlightIds.has(m.message_id) && (!replaces || m.seq < replaces.seq),
  );
  const wire: ChatMessageDTO[] = [];
  if (saved.length === 0 && seed) wire.push(...seed.filter((m) => usable(m.content)));
  for (const m of saved) {
    if (m.status === "complete" && usable(m.content)) wire.push({ role: m.role, content: m.content });
  }
  for (const t of turns) {
    wire.push({ role: "user", content: t.question });
    if (t.state === "complete" && usable(t.text)) wire.push({ role: "assistant", content: t.text });
  }
  wire.push({ role: "user", content: question });
  return wire.length > MAX_WIRE_MESSAGES ? wire.slice(wire.length - MAX_WIRE_MESSAGES) : wire;
}

/** The JSON body of `POST /api/v1/chat/completions` for a saved turn. */
export function buildChatTurnBody(args: {
  model: string;
  messages: ChatMessageDTO[];
  conversationId: string;
  userMessageId: string;
  afterMessageId: string | null;
  /** The saved user message this turn replaces; sent only when set. */
  replacesMessageId?: string | null;
  /** LUM-1017: the ready attachments on the question; sent only when there are some. */
  attachmentIds?: readonly string[];
  /** LUM-878: "Ask online" (with `model: "auto"`); sent only when set. */
  routeHint?: "cloud" | null;
  /** LUM-1040: the project a NEW chat starts in; sent only when set. */
  projectId?: string | null;
  /** LUM-56: look the question up on the web first; sent only when true. */
  webSearch?: boolean;
  /** LUM-1042: the member is talking (voice mode): Core asks for a short spoken-style answer. */
  voice?: boolean;
  /** LUM-1211: "Answer at home": no price check starts from this turn; sent only when true. */
  stayHome?: boolean;
  /** LUM-48: deep research on this question; sent only when true. */
  research?: boolean;
}): ChatCompletionRequest {
  return {
    model: args.model,
    messages: args.messages,
    stream: true,
    conversation_id: args.conversationId,
    user_message_id: args.userMessageId,
    after_message_id: args.afterMessageId,
    ...(args.replacesMessageId ? { replaces_message_id: args.replacesMessageId } : {}),
    ...(args.attachmentIds && args.attachmentIds.length > 0 ? { attachment_ids: [...args.attachmentIds] } : {}),
    ...(args.routeHint ? { route_hint: args.routeHint } : {}),
    ...(args.projectId ? { project_id: args.projectId } : {}),
    ...(args.webSearch === true ? { web_search: true } : {}),
    ...(args.voice === true ? { voice: true } : {}),
    ...(args.stayHome === true ? { stay_home: true } : {}),
    ...(args.research === true ? { research: true } : {}),
  };
}

/**
 * The JSON body of a temporary chat's turn (LUM-1014): `model`, `messages`, `stream` and the
 * two flags that keep a question home: `stay_home` only when true, `history_from_home`
 * whenever the history holds an answer. No `conversation_id`, so Core saves nothing; `buildChatTurnBody` always writes the
 * saved-chat ids and is left alone so a saved turn can never lose its id by accident.
 */
export function buildTemporaryTurnBody(args: {
  model: string;
  messages: ChatMessageDTO[];
  stayHome?: boolean;
  historyFromHome?: boolean;
}): ChatCompletionRequest {
  return {
    model: args.model,
    messages: args.messages,
    stream: true,
    ...(args.stayHome === true ? { stay_home: true } : {}),
    // Said either way once there is an answer: Core takes a missing value as "from home".
    ...(args.messages.some((m) => m.role === "assistant")
      ? { history_from_home: args.historyFromHome === true }
      : {}),
  };
}

/**
 * The saved rows to show. While a replacing turn is streaming, or once Core has named
 * its ids (so it deleted the old rows), everything from its target's `seq` on is hidden:
 * the old answer disappears at once and does not flicker back. A dropped replacing turn
 * (a failed replace) hides nothing, so the old rows show again.
 */
export function visibleSavedRows(
  detail: ConversationDetail | null | undefined,
  turns: readonly InFlightTurn[],
): ConversationMessage[] {
  const rows = messagesBySeq(detail);
  let cut = Infinity;
  for (const t of turns) {
    if (t.replaces && (t.state === "streaming" || t.assistantMessageId)) cut = Math.min(cut, t.replaces.seq);
  }
  return cut === Infinity ? rows : rows.filter((m) => m.seq < cut);
}

/** The steps of the answer saved right after `target`. */
function answerSteps(detail: ConversationDetail, target: ConversationMessage): MessageStep[] {
  return messagesBySeq(detail).find((m) => m.seq > target.seq && m.role === "assistant")?.steps ?? [];
}

/**
 * LUM-56: the answer saved right after `target` carries a web step, so its question was a
 * searched, member-sent turn. Retry, Regenerate and Ask online search again only then.
 */
export function answerSearchedWeb(detail: ConversationDetail, target: ConversationMessage): boolean {
  // The "Used pages saved in your notes" step (LUM-1102) and deep research's (LUM-48) are
  // web-kind steps too, but that turn was not searched.
  return answerSteps(detail, target).some(
    (st) => st.kind === "web" && st.label !== PAGES_USED_LABEL && st.label !== RESEARCH_LABEL,
  );
}

/** LUM-48: the question was sent as deep research (also when Core refused it). */
export function answerResearched(detail: ConversationDetail, target: ConversationMessage): boolean {
  return answerSteps(detail, target).some((st) => st.kind === "web" && st.label === RESEARCH_LABEL);
}

/** The step the server adds when saved pages from notes were in the turn (not a web search). */
export const PAGES_USED_LABEL = "Used pages saved in your notes";
/** The step on every answer to a question sent as deep research. */
export const RESEARCH_LABEL = "Deep research";

/**
 * The question Regenerate re-asks: the last saved user row, when the chat's last row is
 * an assistant answer directly after it. Computed on freshly fetched saved rows, never on
 * an in-flight turn (it has no `seq`).
 */
export function regenerateTarget(saved: readonly ConversationMessage[]): ConversationMessage | null {
  const rows = [...saved].sort((a, b) => a.seq - b.seq);
  const last = rows[rows.length - 1];
  const before = rows[rows.length - 2];
  return last && before && last.role === "assistant" && before.role === "user" ? before : null;
}

export type SendFailureOutcome = "unsent" | "drop-and-refetch" | "error-on-turn" | "new-chat";

/**
 * What a failed send turns into.
 * - `error-on-turn`: Core saved the turn (it named its ids), the answer failed after that.
 * - `new-chat`: the chat is gone (404 `conversation_not_found`) on a new question.
 * - `drop-and-refetch`: a replace that never got ids. Core may or may not have committed the
 *   delete, so the page drops the turn, refetches, and shows what is saved.
 * - `unsent`: a new question Core never saved; Retry resends the same id.
 */
export function classifySendFailure(args: {
  replacing: boolean;
  gotIds: boolean;
  status: number | null;
  error: string | null;
}): SendFailureOutcome {
  if (args.gotIds) return "error-on-turn";
  if (args.replacing) return "drop-and-refetch";
  if (args.status === 404 && args.error === "conversation_not_found") return "new-chat";
  return "unsent";
}
