// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Streaming chat surface — parent plan §"Phase 1 Pass 1.2 item 7" + item 8,
// rebuilt around saved chats in LUM-994.
//
// Core saves every turn itself, inside `POST /api/v1/chat/completions`, so this
// page keeps no transcript of its own:
//
//  * the chat id is in the URL (`/chat/<id>`); `/chat` is a new chat whose id the
//    page mints (`pendingId`) and sends as `conversation_id`;
//  * the transcript is the saved chat from `useConversation`, plus the turn being
//    sent (the "in-flight" turn: question + the answer as it streams) until a
//    refetch holds that answer with a final status;
//  * Stop and a stream error keep the turn on screen and never refill the
//    composer: the question is already saved, so a resend would duplicate it;
//  * a new question that fails before anything is saved (validation, no key, the
//    model is down) stays on screen as "not sent" with Retry, which resends the
//    SAME `user_message_id`; the text also stays in the saved draft (LUM-1015);
//  * Regenerate, Edit and Retry of a saved question send `replaces_message_id`:
//    Core deletes that question and everything after it and saves the new turn;
//  * files and photos (LUM-1017) are uploaded first, shown as chips, and named in
//    `attachment_ids` once they are read. A message sent while a file is still being
//    read waits and goes by itself. If Core refuses before saving the turn, the text
//    and the ready chips go back to the composer.
//
// Every request:
//
//  * carries `Authorization: Bearer <jwt>` + `credentials: "include"`,
//  * benefits from the single-flight 401-refresh interceptor,
//  * can be aborted by the user (the AbortController lives in a ref so the
//    "Stop" button can call `controller.abort()`),
//  * surfaces shipped error literals (`llm_provider_key_missing`,
//    `llm_provider_unavailable`, `last_message_must_be_user`,
//    `system_message_position`, `invalid_model:<id>`, `conversation_not_found`,
//    `stale_history`, ...) through `humaniseChatError` so the inline error copy
//    can match the wire literal in tests.
//
// We intentionally co-locate the `ChatPage` component, the `useModelCatalog`
// hook, and a couple of pure helpers (`humaniseChatError`) in
// the same file. The react-refresh `only-export-components` rule degrades HMR
// slightly when components and helpers share a module — same DX trade-off
// `AuthProvider.tsx` already makes.
/* eslint-disable react-refresh/only-export-components */

import { useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { createPortal } from "react-dom";
import { useLocation, useNavigate, useParams } from "react-router-dom";

import { patchMeWowDismissed } from "../../api/meWow";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { ChatComposer } from "../../components/ChatComposer";
import { transcribeVoice } from "../../api/voice";
import { Button } from "../../components/ui/button";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetTrigger } from "../../components/ui/sheet";
import { useChatsInSidebar, useSidebarSlot } from "../../components/shell/SidebarSlot";
import { AddMenu } from "../../components/AddMenu";
import { InfoTip } from "../../components/page/InfoTip";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { describeError } from "../../copy/errors";
import { help } from "../../copy/help";
import { useShellState } from "../../api/meShell";
import { ArrowDown, PanelLeft, TriangleAlert } from "lucide-react";
import { cn } from "@/lib/utils";
import { AnswerText } from "./AnswerText";
import { stripMarkdown } from "./markdownTokens";
import { pickStartModel } from "./startModel";
import { MessageActions } from "./MessageActions";
import { EDIT_KEEPS_BOTH_COPY, EDIT_WARNING_COPY, EditQuestion } from "./EditQuestion";
import { BranchSwitcher } from "./BranchSwitcher";
import { ChatTopBar } from "./ChatTopBar";
import { savedToExportMessages } from "./exportChat";
import { formatMessageTime } from "./messageTime";
import { answerHtmlFrom, plainHtmlFrom } from "./richCopy";
import { stopReadAloud, useLocalVoiceAvailable, useReadAloud } from "./useReadAloud";
import type { Rating } from "./RatingButtons";
import { useLongPress } from "../../hooks/useLongPress";
import { getChatSavedNoteSeen, markChatSavedNoteSeen } from "../../design/chatSavedNote";
import { useFollowUpsShown } from "../../design/followUpsShown";
import { FollowUps } from "./FollowUps";
import { useFollowUps } from "./useFollowUps";
import { notifyError } from "../../copy/feedback";
import {
  TEMPORARY_ATTACH_OFF,
  TEMPORARY_LEAVE_DESCRIPTION,
  TEMPORARY_LEAVE_TITLE,
  TemporaryChatBanner,
} from "./TemporaryChatBanner";
import { toExportMessages } from "./temporaryThread";
import { useTemporaryChat } from "./useTemporaryChat";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
import { SourcePills } from "./SourcePills";
import { ThinkingBlock } from "./ThinkingBlock";
import { AnswerFooter } from "./AnswerFooter";
import { LongChatNotice } from "./LongChatNotice";
import { answerRanWrite, longChatState, modelLabel, worseState, type LongChatState } from "./answerMeta";
import { getThinkingShown } from "../../design/thinkingShown";
import { useCopyToClipboard } from "../../hooks/useCopyToClipboard";
import { useStickToBottom } from "./useStickToBottom";
import { useChatKeyboard } from "./useChatKeyboard";
import { ChatIdleTimeout, createStreamWatchdog } from "./streamWatchdog";
import {
  CHAT_DELETED_COPY,
  EMPTY_ANSWER_COPY,
  IDLE_TIMEOUT_COPY,
  MESSAGE_NOT_FOUND_COPY,
  STILL_WORKING_COPY,
  chatFailureCopy,
  humaniseChatError,
  humaniseStreamError,
  readErrorDetail,
} from "./chatErrors";
import { AttachmentChips } from "./attachments/AttachmentChips";
import {
  BLIND_MODEL_HINT,
  CANCEL_LABEL,
  DROP_TO_ATTACH,
  WAITING_SLOW,
  answerNotes,
  emptyQuestion,
  removeOrRetryLabel,
  waitingLabel,
} from "./attachments/copy";
import { MessageAttachments } from "./attachments/MessageAttachments";
import { useChatAttachments, type AttachmentChip } from "./attachments/useChatAttachments";
import { useChatDropZone } from "./attachments/useChatDropZone";
import { useIngestLimits } from "./attachments/useIngestLimits";
import { ChatHome } from "./ChatHome";
import { ModelChip } from "./ModelChip";
import { EmptyState } from "../../components/page/EmptyState";
import { PersonalInstructionsHint } from "../_shared/PersonalInstructionsHint";
import { PrivacyBlockedHint } from "../_shared/PrivacyBlockedHint";
import { catalogHasPrivacyBlock } from "../_shared/privacyBlockCopy";
import { ServiceDegradationBanner } from "../_shared/ServiceDegradationBanner";
import { useServiceHealth } from "../_shared/useServiceHealth";
import { useDocuments } from "../documents/useDocuments";
import { useDocumentsSseInvalidation } from "../documents/useDocumentsSseInvalidation";
import type { ChatPrefillState } from "../wow/askAboutEntity";
import { WowGate } from "../wow/WowGate";
import { ModelDownloadStatus } from "../setup/ModelDownloadStatus";
import { useModelDownload } from "../setup/useModelDownload";
import { pageDocs } from "../../copy/helpDocs";
import type { ChatMessageDTO, ChatRole, MessageStep } from "../../api/chat";
import type { MessageAttachment } from "../../api/chatAttachments";
import { ApiError, type ApiClient } from "../../api/client";
import {
  continueConversation,
  clearMessageRating,
  forkConversation,
  requestChatSummary,
  setMessageRating,
  switchBranch,
  type ConversationDetail,
  type ConversationMessage,
} from "../../api/conversations";
import type { ModelDescriptor, ModelsResponse } from "../../api/models";
import {
  deleteDraft,
  getDraft,
  makeChatDraftKey,
  setDraft,
} from "../../pwa/drafts";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { consumeChatStream } from "./ChatStream";
import { sourceItems, type SourceItem } from "./sourceNames";
import { ChatListPanel } from "./ConversationSidebar";
import {
  afterMessageIdFor,
  buildChatTurnBody,
  buildWireMessages,
  classifySendFailure,
  isFinalStatus,
  regenerateTarget,
  visibleSavedRows,
  type InFlightTurn,
  type ReplaceTarget,
} from "./chatTurn";
import { uploadLegacyThreads } from "./legacyThreadUpload";
import {
  getLastOpenConversationId,
  invalidateConversation,
  setLastOpenConversationId,
  useConversation,
  conversationDetailQueryKey,
  conversationsQueryKey,
} from "./useConversations";
import { randomUuid } from "../../util/uuid";

const DEFAULT_MODEL = "claude";

// The error copy moved to chatErrors.ts (LUM-1015); these stay importable from here.
export { CHAT_DELETED_COPY, STALE_HISTORY_COPY, humaniseChatError } from "./chatErrors";
const CONTINUE_QUESTION = "Continue";
const FAILED_ANSWER_COPY = "This answer could not be completed.";
const STOPPED_COPY = "Stopped";

/** Router state a navigation to `/chat` may carry. */
interface ChatLocationState extends Partial<ChatPrefillState> {
  /** "New chat": stay on a new chat instead of reopening the last open one. */
  newChat?: boolean;
}

function ChatLibraryEmptyState(): JSX.Element {
  return (
    <EmptyState
      className="rounded-xl border border-border py-6"
      title="No documents in your library yet"
      helperText="Chat answers from the documents in your library. Upload a file, or add a feed or web page, and Lumogis can answer from it."
      actions={[
        { label: "Upload a file", href: "/documents", primary: true },
        { label: "Add a feed or web page", href: "/settings/feeds" },
      ]}
    />
  );
}

/** What the transcript shows: a saved message, or a turn being sent. */
interface DisplayMessage {
  id: string;
  role: ChatRole;
  content: string;
  createdAt: number;
  status: ConversationMessage["status"];
  /** The documents the answer drew on. */
  sources: SourceItem[];
  /** Set only on a turn that failed outside the model (transport, unreadable chunk). */
  errorDetail?: string;
  /** A saved row, or a turn this page is sending. */
  kind: "saved" | "inflight";
  /** The saved id, or Core's id once the first chunk named it. */
  messageId: string | null;
  /** Saved rows only. */
  seq: number | null;
  /** The model hit its length limit; the status is still "complete". */
  cutOff: boolean;
  /** A question Core never saved (the send failed before the first chunk). */
  unsent: boolean;
  /** LUM-1017: the files and photos on a question. */
  attachments?: MessageAttachment[];
  /** LUM-1017: what to tell the reader under an answer about the files it was asked about. */
  notes?: string[];
  /** LUM-1013: the model's thinking for an answer; display only, never part of `content`. */
  thinking?: string;
  /** LUM-1013: what the answer did (documents searched, tools used). */
  steps: MessageStep[];
  /** LUM-1013: the model that wrote an answer; null when unknown. */
  model: string | null;
  /** LUM-1014: ids of this message and its versions (saved rows only), and whether they differ. */
  siblings?: string[] | null;
  siblingsDiffer?: boolean;
  /** LUM-1047: the caller's own thumbs on a saved answer. */
  rating: Rating;
}

const NOT_SAVED = { kind: "inflight", messageId: null, seq: null, cutOff: false, unsent: false, rating: null } as const;

function savedToDisplay(m: ConversationMessage, notes: Record<string, string[]>): DisplayMessage {
  return {
    id: m.message_id,
    role: m.role,
    content: m.content,
    createdAt: Date.parse(m.created_at) || 0,
    status: m.status,
    sources: sourceItems(m.source_refs ?? []),
    kind: "saved",
    messageId: m.message_id,
    seq: m.seq,
    // The flag only means something on a finished answer.
    cutOff: m.cut_off === true && m.status === "complete",
    unsent: false,
    attachments: m.role === "user" ? (m.attachments ?? undefined) : undefined,
    notes: notes[m.message_id],
    thinking: m.thinking ?? undefined,
    steps: m.steps ?? [],
    model: m.model,
    siblings: m.siblings ?? null,
    siblingsDiffer: m.siblings_differ === true,
    rating: m.rating ?? null,
  };
}

function turnToDisplay(t: InFlightTurn, notes: Record<string, string[]>): DisplayMessage[] {
  const unsent = t.state === "unsent";
  const user: DisplayMessage = {
    id: t.userMessageId,
    role: "user",
    content: t.question,
    createdAt: t.createdAt,
    status: "complete",
    sources: [],
    ...NOT_SAVED,
    unsent,
    errorDetail: unsent ? t.errorDetail : undefined,
    attachments: t.attachments,
    steps: [],
    model: null,
  };
  if (unsent) return [user];
  const status: DisplayMessage["status"] =
    t.state === "streaming" ? "streaming" : t.state === "aborted" ? "stopped" : t.state === "error" ? "error" : "complete";
  return [
    user,
    {
      id: t.assistantMessageId ?? `a_${t.userMessageId}`,
      role: "assistant",
      content: t.text,
      createdAt: t.createdAt,
      status,
      sources: t.sources,
      errorDetail: t.errorDetail,
      ...NOT_SAVED,
      messageId: t.assistantMessageId,
      cutOff: t.cutOff === true && t.state === "complete",
      notes: t.assistantMessageId !== null ? notes[t.assistantMessageId] : undefined,
      thinking: t.thinking,
      steps: t.steps ?? [],
      model: t.model ?? null,
    },
  ];
}

const NO_TURNS: InFlightTurn[] = [];

interface SendOptions {
  question: string;
  /** Retry of an unsent turn: its id is reused, so Core can never save the question twice. */
  userMessageId?: string;
  /** A replace: the saved question being replaced, with the chat as just fetched. */
  replace?: { target: ReplaceTarget; detail: ConversationDetail };
  /** The chat as just fetched (Retry of an unsent turn). */
  freshDetail?: ConversationDetail;
  fromComposer?: boolean;
  isEdit?: boolean;
  /** Already waited once on 409 `answer_in_progress`. */
  inProgressRetried?: boolean;
  /** Skip the "already streaming" guard (the automatic second try). */
  force?: boolean;
  /** LUM-1017: the files and photos on this question (ready, or the original message's on a resend). */
  attachments?: MessageAttachment[];
}

interface SeedState {
  /** The chat the seed belongs to; `null` = the next new chat. */
  chatId: string | null;
  messages: ChatMessageDTO[];
  at: number;
}

export interface ChatPageProps {
  /**
   * LUM-1014: a temporary chat at `/chat/temporary`. No `conversation_id` is sent, so Core saves
   * nothing; the thread lives in this page's state (`useTemporaryChat`) and is gone when the page
   * unmounts. `App.tsx` gives the saved and temporary routes different `key`s, so React Router
   * never carries one page's state into the other.
   */
  temporary?: boolean;
}

export function ChatPage({ temporary = false }: ChatPageProps = {}): JSX.Element {
  const { client, tokens } = useAuth();
  const signedIn = useUser();
  const queryClient = useQueryClient();
  const location = useLocation();
  const navigate = useNavigate();
  const routeParams = useParams<{ conversationId?: string }>();
  const conversationId = temporary ? undefined : routeParams.conversationId;
  const online = useOnlineStatus();
  const serviceHealth = useServiceHealth(client);
  const refreshHealth = serviceHealth.refresh;
  const { models, defaultModelId, modelError, refreshModels } = useModelCatalog(client);
  // LUM-310 / LUM-1061: start on the household default when this person can use it,
  // else on a model that can answer. The server lists enabled models first, but do
  // not rely on the order.
  const initialModel = pickStartModel(models, defaultModelId) ?? DEFAULT_MODEL;

  // LUM-853: first run on a default install. The onboarding modal is dark when
  // auth is off (ADR 059 as amended), so an empty library is announced here,
  // on the first screen. "Empty" means the list LOADED with zero rows — never
  // while loading, never on error (no flash, no false claim).
  // (A Postgres outage reads as an empty library here, because services/documents.py
  // list_documents returns [] on a DB error — accepted, P2. A failed background
  // refetch keeps the last data, so the state persists while the server fails.)
  const documentsQuery = useDocuments(client, { pollWhileBusy: false });
  const libraryEmpty = documentsQuery.isSuccess && documentsQuery.data.documents.length === 0;
  useDocumentsSseInvalidation(tokens, { enabled: libraryEmpty });

  // LUM-1009 D15a: while Core is still downloading the chat model, a failed send says so.
  // Send stays enabled — a household may already chat through an online AI, and the page
  // cannot tell which model is local.
  const modelDownload = useModelDownload();
  const chatDownloading =
    modelDownload !== null &&
    modelDownload.state !== "ready" &&
    modelDownload.state !== "failed" &&
    modelDownload.items.some((i) => i.role === "chat" && i.state !== "ready");
  const chatDownloadingRef = useRef(false);
  chatDownloadingRef.current = chatDownloading;

  // --- which chat -----------------------------------------------------------
  // `/chat` is a new chat. Its id is minted here and becomes the saved chat's id on
  // the first send, so the URL can move to `/chat/<id>` without the page changing
  // chats (the key below is the same before and after).
  const [pendingId, setPendingId] = useState(() => randomUuid());
  // The model chosen per chat (a new chat is keyed by its pending id).
  const [modelByChat, setModelByChat] = useState<Record<string, string>>({});
  const [prevConversationId, setPrevConversationId] = useState(conversationId);
  // The pending id `startNewChat` minted, with the model that chat carries over (LUM-1013).
  const [carried, setCarried] = useState<{ id: string; model: string } | null>(null);
  if (prevConversationId !== conversationId) {
    setPrevConversationId(conversationId);
    // Back on `/chat` from a chat: the old pending id may now name a saved chat. The id
    // `startNewChat` just minted is replaced too (the move to `/chat` is seen after it), so
    // the model it carried over moves to the replacement.
    if (prevConversationId !== undefined && conversationId === undefined) {
      const fresh = randomUuid();
      setPendingId(fresh);
      if (carried !== null && carried.id === pendingId) {
        const carriedModel = carried.model;
        setModelByChat((prev) => ({ ...prev, [fresh]: carriedModel }));
        setCarried({ id: fresh, model: carriedModel });
      }
    }
  }
  const chatKey = conversationId ?? pendingId;

  const [streaming, setStreaming] = useState(false);
  // While another device is still writing the last answer (or a reload opened the chat mid-answer),
  // the detail refetches on a backoff until it settles. While this page streams the answer itself
  // there is nothing to wait for.
  const detailQ = useConversation(client, conversationId ?? null, { waitForSettle: !streaming });
  const detail = detailQ.data;

  const [input, setInput] = useState("");
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  // Transient stream status (LUM-876), e.g. "Loading model on your machine…".
  // Shown in the empty assistant bubble only; never stored with the answer.
  const [streamStatus, setStreamStatus] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  // The saved question being edited (LUM-1015), and what a screen reader hears when an answer ends.
  const [editing, setEditing] = useState<{ messageId: string; text: string } | null>(null);
  const [announcement, setAnnouncement] = useState("");
  // LUM-1014: asking again may repeat a write action: confirm first. `run` is what the button does.
  const [rerun, setRerun] = useState<{ confirmLabel: string; actionLabel: string | null; run: () => void } | null>(null);
  // A version switch or fork in flight (the arrows wait for it).
  const [branchBusy, setBranchBusy] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const stick = useStickToBottom(scrollRef, contentRef);
  const regenerating = useRef(false);
  const modelsRef = useRef<ModelDescriptor[]>([]);
  modelsRef.current = models;
  const sendTurnRef = useRef<((opts: SendOptions) => Promise<void>) | null>(null);
  // Phone: the chat list opens in a sheet (LUM-993).
  const [chatsOpen, setChatsOpen] = useState(false);
  // LUM-1048: one desktop sidebar. With the shell's sidebar expanded and laid out, the chat
  // list is portalled into it; otherwise it lives in the Chats drawer.
  const sidebarSlot = useSidebarSlot();
  const chatsInSidebar = useChatsInSidebar();
  useEffect(() => {
    // Widening the window with the drawer open must not leave it open to come back later.
    if (chatsInSidebar) setChatsOpen(false);
  }, [chatsInSidebar]);
  // LUM-1047: "Chats are saved" shows until the first message is sent on this device (read once
  // per mount), then never again; the same sentence stays in the chat page's (i).
  const [showSavedNote, setShowSavedNote] = useState(() => !getChatSavedNoteSeen());
  const noteFirstSend = useCallback(() => {
    markChatSavedNoteSeen();
    setShowSavedNote(false);
  }, []);
  const shell = useShellState();

  // --- files and photos (LUM-1017) ------------------------------------------------
  const limits = useIngestLimits(client);
  const chatAttachments = useChatAttachments(client, limits);
  const attachmentChips = chatAttachments.chips;
  const {
    add: addFiles,
    clearAfterSend: clearChipsForSend,
    restore: restoreChipsToComposer,
    release: releaseChips,
    markReading: recheckChips,
  } = chatAttachments;
  // Send pressed while a file is still being read: the message waits, and goes by itself.
  const [waiting, setWaiting] = useState(false);
  const [waitingSlow, setWaitingSlow] = useState(false);
  // Send pressed with a failed chip: say which, for as long as it is still there.
  const [blockAttempted, setBlockAttempted] = useState(false);
  const notReadyBounces = useRef(0);
  // What to tell the reader under an answer about its files, by the answer's id. Core does not
  // save it, so it is kept here for the life of the page, across the move to the saved copy.
  const [answerNotesById, setAnswerNotesById] = useState<Record<string, string[]>>({});
  const pendingNames = attachmentChips.filter((c) => c.phase === "uploading" || c.phase === "reading").map((c) => c.name);
  const failedNames = attachmentChips.filter((c) => c.phase === "failed").map((c) => c.name);

  // The turns this page is sending, for one chat; ignored once another chat is open.
  const [turnState, setTurnState] = useState<{ chatId: string; items: InFlightTurn[] }>({
    chatId: chatKey,
    items: NO_TURNS,
  });
  const turns = turnState.chatId === chatKey ? turnState.items : NO_TURNS;

  const addTurn = useCallback((chatId: string, turn: InFlightTurn) => {
    setTurnState((prev) => ({ chatId, items: prev.chatId === chatId ? [...prev.items, turn] : [turn] }));
  }, []);
  const patchTurn = useCallback((chatId: string, userMessageId: string, patch: Partial<InFlightTurn>) => {
    setTurnState((prev) =>
      prev.chatId !== chatId
        ? prev
        : { chatId, items: prev.items.map((t) => (t.userMessageId === userMessageId ? { ...t, ...patch } : t)) },
    );
  }, []);
  const appendToTurn = useCallback((chatId: string, userMessageId: string, delta: string) => {
    setTurnState((prev) =>
      prev.chatId !== chatId
        ? prev
        : {
            chatId,
            items: prev.items.map((t) => (t.userMessageId === userMessageId ? { ...t, text: t.text + delta } : t)),
          },
    );
  }, []);
  // LUM-1013: thinking and steps stream into the turn like text does, in their own fields.
  const appendThinkingToTurn = useCallback((chatId: string, userMessageId: string, delta: string) => {
    setTurnState((prev) =>
      prev.chatId !== chatId
        ? prev
        : {
            chatId,
            items: prev.items.map((t) =>
              t.userMessageId === userMessageId ? { ...t, thinking: (t.thinking ?? "") + delta } : t,
            ),
          },
    );
  }, []);
  const appendStepToTurn = useCallback((chatId: string, userMessageId: string, step: MessageStep) => {
    setTurnState((prev) =>
      prev.chatId !== chatId
        ? prev
        : {
            chatId,
            items: prev.items.map((t) =>
              t.userMessageId === userMessageId ? { ...t, steps: [...(t.steps ?? []), step] } : t,
            ),
          },
    );
  }, []);
  const dropTurn = useCallback((chatId: string, userMessageId: string) => {
    setTurnState((prev) =>
      prev.chatId !== chatId ? prev : { chatId, items: prev.items.filter((t) => t.userMessageId !== userMessageId) },
    );
  }, []);

  // A turn is dropped once a refetch holds its answer with a final status: from
  // then on the saved copy is what the page shows.
  useEffect(() => {
    if (detail === undefined || turns.length === 0) return;
    const settled = new Set(
      turns
        .filter(
          (t) =>
            t.state !== "streaming" &&
            t.assistantMessageId !== null &&
            detail.messages.some((m) => m.message_id === t.assistantMessageId && isFinalStatus(m.status)),
        )
        .map((t) => t.userMessageId),
    );
    if (settled.size === 0) return;
    setTurnState((prev) =>
      prev.chatId !== chatKey ? prev : { chatId: chatKey, items: prev.items.filter((t) => !settled.has(t.userMessageId)) },
    );
  }, [detail, turns, chatKey]);

  // --- the model ------------------------------------------------------------
  const model = modelByChat[chatKey] ?? detail?.model ?? initialModel;
  const setModel = useCallback((chatId: string, id: string) => {
    setModelByChat((prev) => (prev[chatId] === id ? prev : { ...prev, [chatId]: id }));
  }, []);

  // Move the chat off a model that is listed but off (no API key, not turned on,
  // privacy mode) once one is on: on a fresh install Lumogis Web often opens before
  // the orchestrator answers, the page falls back to DEFAULT_MODEL, and "claude —
  // no API key" stuck although the local model was ready (LUM-310). The picker
  // disables off models, so this never overrides a choice the user could have made.
  useEffect(() => {
    if (models.length === 0) return;
    const current = models.find((m) => m.id === model);
    if (current?.enabled) return;
    // Nothing usable and the current model is listed: stay (the picker says why).
    const next = current && !models.some((m) => m.enabled) ? undefined : pickStartModel(models, defaultModelId);
    if (next && next !== model) setModel(chatKey, next);
  }, [chatKey, defaultModelId, model, models, setModel]);

  // --- temporary chat (LUM-1014) ---------------------------------------------------
  // Always called (hooks cannot be conditional); it does nothing until `send`.
  const tmp = useTemporaryChat({
    client,
    model,
    onError: setSubmitError,
    onRestoreComposer: (text) => {
      setInput(text);
      composerRef.current?.focus();
    },
    onReopenEdit: (id, text) => setEditing({ messageId: id, text }),
    onAnnounce: setAnnouncement,
  });
  const tmpTurns = tmp.turns;
  const isStreaming = temporary ? tmp.streaming : streaming;

  // --- follow-up suggestions (LUM-1041) --------------------------------------------
  // Up to three questions under the latest complete answer of a writable chat, asked for
  // after the answer finished streaming in this page session. Page state only.
  const [followUpsOn] = useFollowUpsShown();
  const {
    suggestionsFor: followUpsFor,
    request: requestFollowUps,
    cancel: cancelFollowUps,
    clear: clearFollowUps,
  } = useFollowUps({ client, enabled: followUpsOn });
  // User row ids whose answer was seen streaming here (the user row's id never changes
  // during a turn; the assistant row is rekeyed), and assistant row ids already asked for.
  const streamedForRef = useRef(new Set<string>());
  const requestedRef = useRef(new Set<string>());
  const prevChatRef = useRef(conversationId);

  // --- long chats (LUM-1013) ------------------------------------------------------
  // The worst fit seen per chat this page has sent a turn in (the notice is sticky for the
  // page's life), and the chats whose notice was dismissed. Page state only: Core stores no
  // fit, so a reloaded chat shows no notice until its next turn.
  const [longChatByChat, setLongChatByChat] = useState<Record<string, LongChatState>>({});
  const [dismissedLongChat, setDismissedLongChat] = useState<ReadonlySet<string>>(() => new Set());

  // --- the summary-only and shared chats --------------------------------------
  const [seed, setSeed] = useState<SeedState | null>(null);
  const readOnly = detail?.read_only === true;
  const legacySummaryChat =
    detail !== undefined && !readOnly && detail.messages.length === 0 && detail.summary.trim().length > 0;
  const activeSeed =
    seed !== null &&
    (seed.chatId === null ? conversationId === undefined || conversationId === pendingId : seed.chatId === conversationId)
      ? seed
      : null;

  // A chat that has only a summary (from before chats were saved, or from another
  // client) continues in place: the continue seed becomes the first messages of
  // the saved chat on the first send.
  const seedLoadingFor = useRef<string | null>(null);
  const [seedFailed, setSeedFailed] = useState<string | null>(null);
  useEffect(() => {
    if (!legacySummaryChat || conversationId === undefined) return;
    if (seed?.chatId === conversationId || seedLoadingFor.current === conversationId) return;
    seedLoadingFor.current = conversationId;
    continueConversation(client, conversationId)
      .then((res) => setSeed({ chatId: conversationId, messages: res.seed_messages, at: Date.now() }))
      .catch(() => setSeedFailed(conversationId));
  }, [client, conversationId, legacySummaryChat, seed?.chatId]);

  // --- composer drafts --------------------------------------------------------
  /** Mirrors composer text for IndexedDB flush on chat switches / unload. */
  const inputMirrorRef = useRef("");
  const draftTimerRef = useRef<number | null>(null);
  const prevChatKeyRef = useRef<string | null>(null);
  const submissionBackupRef = useRef("");
  const lastChatKeyRef = useRef<string | null>(null);
  const wowDismissOnSendRef = useRef(false);
  const suppressDraftHydrateRef = useRef(false);

  useEffect(() => {
    inputMirrorRef.current = input;
  }, [input]);

  const applyComposerPrefill = useCallback(
    (text: string, options?: { wowDismissOnSend?: boolean }) => {
      wowDismissOnSendRef.current = options?.wowDismissOnSend === true;
      suppressDraftHydrateRef.current = true;
      setInput(text);
      inputMirrorRef.current = text;
      composerRef.current?.focus();
    },
    [],
  );

  useEffect(() => {
    const state = location.state as ChatLocationState | null;
    if (state === null || state === undefined || typeof state.prefill !== "string") {
      return;
    }
    wowDismissOnSendRef.current = state.wowDismissOnSend === true;
    applyComposerPrefill(state.prefill);
    // Consume the prefill, but stay a new chat: an empty state would send `/chat` back to the last open chat.
    void navigate(location.pathname, { replace: true, state: { newChat: true } });
  }, [applyComposerPrefill, location.pathname, location.state, navigate]);

  useEffect(() => {
    lastChatKeyRef.current = chatKey;
  }, [chatKey]);

  const cancelStream = useCallback((): void => {
    abortRef.current?.abort();
    abortRef.current = null;
    // Stop, and leaving the chat, also end a send that is waiting for a file (LUM-1017).
    setWaiting(false);
  }, []);

  // Old per-tab threads are uploaded once (LUM-994), then the list is read again.
  useEffect(() => {
    void uploadLegacyThreads(client).then(() => queryClient.invalidateQueries({ queryKey: conversationsQueryKey }));
  }, [client, queryClient]);

  // The chat open now is the one `/chat` reopens when you come back to Chat.
  useEffect(() => {
    if (conversationId !== undefined) setLastOpenConversationId(conversationId);
  }, [conversationId]);

  // `/chat` with no id: an old `?session=<id>` link (LUM-414) opens that chat; otherwise
  // the chat that was open last, unless the navigation asked for a new chat.
  useEffect(() => {
    if (temporary) return; // /chat/temporary has no id, and must not jump to the last saved chat
    if (conversationId !== undefined) return;
    const session = new URLSearchParams(location.search).get("session");
    if (session !== null && session.length > 0) {
      void navigate(`/chat/${encodeURIComponent(session)}`, { replace: true });
      return;
    }
    const state = location.state as ChatLocationState | null;
    if (state?.newChat === true || typeof state?.prefill === "string") return;
    const last = getLastOpenConversationId();
    if (last !== null) void navigate(`/chat/${encodeURIComponent(last)}`, { replace: true });
  }, [conversationId, location.search, location.state, navigate, temporary]);

  /** The chat is gone (deleted here or elsewhere): close it and say so. */
  const closeDeletedChat = useCallback(
    (id: string | undefined) => {
      if (id !== undefined && getLastOpenConversationId() === id) setLastOpenConversationId(null);
      cancelStream();
      // A new chat gets a new id: the old one is gone for good (Core answers 404 to it).
      setPendingId(randomUuid());
      void navigate("/chat", { replace: true, state: { newChat: true } });
      setSubmitError(CHAT_DELETED_COPY);
      void invalidateConversation(queryClient, null);
    },
    [cancelStream, navigate, queryClient],
  );

  const detailError = detailQ.error;
  const detailMissing = detailError instanceof ApiError && detailError.status === 404;
  useEffect(() => {
    if (detailMissing && conversationId !== undefined) closeDeletedChat(conversationId);
  }, [closeDeletedChat, conversationId, detailMissing]);

  // A temporary chat is only state: warn before a reload or close drops it.
  useEffect(() => {
    if (!temporary || tmpTurns.length === 0) return;
    const warn = (e: BeforeUnloadEvent): void => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [temporary, tmpTurns.length]);
  // NOTE (LUM-1014): the nav rail is not intercepted (`BrowserRouter` has no `useBlocker`);
  // the banner says the chat is gone when you leave. Needs a data router to do more.
  const { confirm, dialog } = useConfirm();
  const confirmLeaveTemporary = useCallback(async (): Promise<boolean> => {
    if (!temporary || tmpTurns.length === 0) return true;
    return confirm({
      title: TEMPORARY_LEAVE_TITLE,
      description: TEMPORARY_LEAVE_DESCRIPTION,
      confirmLabel: "Leave",
    });
  }, [confirm, temporary, tmpTurns.length]);


  // Leaving a chat asks Core for its summary now, rather than after 30 quiet minutes.
  const summariseLeft = useCallback(() => {
    if (conversationId === undefined) return;
    const hasMessages = (detail?.messages.length ?? 0) > 0 || turns.length > 0;
    if (!hasMessages) return;
    void requestChatSummary(client, conversationId).catch(() => undefined);
  }, [client, conversationId, detail, turns.length]);

  /**
   * Open a new chat. `seed` becomes its first messages (a summary carried over, or a shared
   * chat continued); `skipSummarise` is for callers that already asked for the summary. The new
   * chat starts on the model this one used.
   */
  const startNewChat = useCallback(
    (opts?: { seed?: ChatMessageDTO[]; skipSummarise?: boolean }) => {
      cancelStream();
      if (opts?.skipSummarise !== true) summariseLeft();
      setSubmitError(null);
      setSeed(opts?.seed ? { chatId: null, messages: opts.seed, at: Date.now() } : null);
      const nextId = randomUuid();
      setModelByChat((prev) => ({ ...prev, [nextId]: model }));
      setCarried({ id: nextId, model });
      setPendingId(nextId);
      void navigate("/chat", { state: { newChat: true } });
    },
    [cancelStream, model, navigate, summariseLeft],
  );
  // The three handlers below await a confirmation only when a temporary chat has turns, so every
  // other path stays synchronous. After the await they read nothing stale from the closure:
  // "Leave" discards the temporary chat as it is by then.
  const handleNewChat = useCallback(async (): Promise<void> => {
    if (temporary) {
      if (tmpTurns.length > 0 && !(await confirmLeaveTemporary())) return;
      void navigate("/chat", { state: { newChat: true } });
      return;
    }
    startNewChat();
  }, [confirmLeaveTemporary, navigate, startNewChat, temporary, tmpTurns.length]);
  const handleTemporaryChat = useCallback(async (): Promise<void> => {
    if (temporary) {
      if (tmpTurns.length === 0 || !(await confirmLeaveTemporary())) return;
      tmp.reset();
      return;
    }
    cancelStream();
    summariseLeft();
    void navigate("/chat/temporary");
  }, [cancelStream, confirmLeaveTemporary, navigate, summariseLeft, temporary, tmp, tmpTurns.length]);

  const handleOpenChat = useCallback(
    async (id: string): Promise<void> => {
      if (id === conversationId) return;
      if (temporary && tmpTurns.length > 0 && !(await confirmLeaveTemporary())) return;
      cancelStream();
      summariseLeft();
      setSeed(null);
      setSubmitError(null);
      void navigate(`/chat/${encodeURIComponent(id)}`);
    },
    [cancelStream, confirmLeaveTemporary, conversationId, navigate, summariseLeft, temporary, tmpTurns.length],
  );

  const handleDeleted = useCallback(
    (id: string) => {
      if (getLastOpenConversationId() === id) setLastOpenConversationId(null);
      if (id !== conversationId) return;
      cancelStream();
      setSeed(null);
      void navigate("/chat", { state: { newChat: true } });
    },
    [cancelStream, conversationId, navigate],
  );

  // A household-shared chat is read-only: "Continue in a new chat" carries its seed into a new one.
  const [continueError, setContinueError] = useState<string | null>(null);
  const handleContinueInNewChat = useCallback(async () => {
    if (conversationId === undefined) return;
    setContinueError(null);
    try {
      const res = await continueConversation(client, conversationId);
      startNewChat({ seed: res.seed_messages, skipSummarise: true });
    } catch {
      setContinueError("Could not start a new chat from this one. Try again.");
    }
  }, [client, conversationId, startNewChat]);

  // Phase 3C: hydrate composer from IndexedDB per chat; flush outgoing chat draft before loading the next.
  useEffect(() => {
    if (temporary) return; // composer text of a temporary chat never reaches IndexedDB
    const currentId = chatKey;
    const prevId = prevChatKeyRef.current;

    if (prevId !== null && prevId !== currentId) {
      if (draftTimerRef.current !== null) {
        clearTimeout(draftTimerRef.current);
        draftTimerRef.current = null;
      }
      void setDraft(makeChatDraftKey(prevId), inputMirrorRef.current);
    }

    prevChatKeyRef.current = currentId;

    let cancelled = false;
    void (async () => {
      const mirrorBeforeHydrate = inputMirrorRef.current;
      const d = await getDraft(makeChatDraftKey(currentId));
      if (cancelled) return;
      // Still on this chat (user did not switch away).
      if (lastChatKeyRef.current !== currentId) return;
      if (suppressDraftHydrateRef.current) {
        suppressDraftHydrateRef.current = false;
        return;
      }
      // If the user typed while IndexedDB was slow, do not stomp live input.
      if (inputMirrorRef.current !== mirrorBeforeHydrate) return;
      setInput(d ?? "");
      inputMirrorRef.current = d ?? "";
    })();

    return () => {
      cancelled = true;
    };
  }, [chatKey, temporary]);

  useEffect(() => {
    if (temporary) return;
    return () => {
      if (draftTimerRef.current !== null) {
        clearTimeout(draftTimerRef.current);
        draftTimerRef.current = null;
      }
      const id = lastChatKeyRef.current;
      if (!id) return;
      void setDraft(makeChatDraftKey(id), inputMirrorRef.current);
    };
  }, [temporary]);

  const schedulePersistDraft = useCallback(
    (raw: string) => {
      if (temporary) return;
      const key = makeChatDraftKey(chatKey);
      if (draftTimerRef.current !== null) {
        clearTimeout(draftTimerRef.current);
        draftTimerRef.current = null;
      }
      draftTimerRef.current = window.setTimeout(() => {
        draftTimerRef.current = null;
        void setDraft(key, raw);
      }, 400);
    },
    [chatKey, temporary],
  );

  // Cancel any in-flight stream when another chat opens or the component
  // unmounts so we don't spill deltas into the wrong bubble. (`chatKey` is the
  // same before and after a new chat gets its `/chat/<id>` URL.)
  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [chatKey]);

  // --- what the transcript shows ------------------------------------------------
  const savedRows = useMemo(() => {
    const inFlightIds = new Set<string>();
    for (const t of turns) {
      inFlightIds.add(t.userMessageId);
      if (t.assistantMessageId) inFlightIds.add(t.assistantMessageId);
    }
    // System rows are context for the model, not part of the conversation shown. A replacing
    // turn hides the rows it replaces while it streams (and once Core deleted them).
    return visibleSavedRows(detail, turns).filter((m) => m.role !== "system" && !inFlightIds.has(m.message_id));
  }, [detail, turns]);

  const rows = useMemo<DisplayMessage[]>(() => {
    const out: DisplayMessage[] = [];
    if (temporary) {
      for (const t of tmpTurns) out.push(...turnToDisplay(t, {}));
      return out;
    }
    // The seed shows until the saved chat holds it.
    if (activeSeed !== null && (detail?.messages.length ?? 0) === 0) {
      activeSeed.messages.forEach((m, i) =>
        out.push({
          id: `seed-${i}`,
          role: m.role,
          content: m.content,
          createdAt: activeSeed.at,
          status: "complete",
          sources: [],
          steps: [],
          model: null,
          ...NOT_SAVED,
        }),
      );
    }
    for (const m of savedRows) out.push(savedToDisplay(m, answerNotesById));
    for (const t of turns) out.push(...turnToDisplay(t, answerNotesById));
    return out;
  }, [activeSeed, answerNotesById, detail, savedRows, temporary, tmpTurns, turns]);

  // Turns Core has ids for: its rows are the chat's newest, whether or not a refetch has caught up.
  const sentTurns = useMemo(() => turns.filter((t) => t.assistantMessageId !== null), [turns]);
  const newestTurn = sentTurns.length > 0 ? sentTurns[sentTurns.length - 1]! : null;
  const seedPending =
    legacySummaryChat && activeSeed === null && seedFailed !== conversationId && conversationId !== undefined;
  const opening = conversationId !== undefined && !detailMissing && ((detail === undefined && !detailQ.isError) || seedPending);
  const detailFailed = conversationId !== undefined && detailQ.isError && detail === undefined && !detailMissing;
  const threadEmpty = rows.length === 0 && !opening && !readOnly && !legacySummaryChat && !detailFailed;
  // Existing chat: send only once the page knows its newest message (the stale-history guard needs it),
  // or already holds a turn that has Core's ids.
  const knowsChat = conversationId === undefined || newestTurn !== null || detail !== undefined;
  const canSend = knowsChat && !seedPending && !readOnly;
  // Controls (LUM-1015): only on a saved chat this member can write to.
  const canChange = temporary
    ? online && !tmp.streaming
    : canSend && !streaming && !branchBusy && online && conversationId !== undefined;
  const lastAssistantId = [...rows].reverse().find((r) => r.role === "assistant")?.id ?? null;
  const lastUserId = [...rows].reverse().find((r) => r.role === "user" && !r.unsent)?.messageId ?? null;
  const lastUserRowId = [...rows].reverse().find((r) => r.role === "user" && !r.unsent)?.id ?? null;

  // LUM-1041: ask for follow-ups once the latest answer completed in this page session.
  // A reopened chat never triggers: its answer was never seen streaming here.
  useEffect(() => {
    let at = -1;
    for (let i = rows.length - 1; i >= 0; i--) {
      if (rows[i]!.role === "assistant") {
        at = i;
        break;
      }
    }
    if (at < 0) return;
    const last = rows[at]!;
    let prevUser: DisplayMessage | null = null;
    for (let i = at - 1; i >= 0; i--) {
      if (rows[i]!.role === "user") {
        prevUser = rows[i]!;
        break;
      }
    }
    if (prevUser === null) return;
    if (last.status === "streaming") {
      streamedForRef.current.add(prevUser.id);
      return;
    }
    if (
      !streamedForRef.current.has(prevUser.id) ||
      last.status !== "complete" ||
      requestedRef.current.has(last.id) ||
      last.cutOff ||
      last.content.trim().length === 0 ||
      last.model === null ||
      prevUser.unsent ||
      // A Continue turn's question is the word "Continue" and its answer only the tail.
      prevUser.content === CONTINUE_QUESTION ||
      !followUpsOn ||
      readOnly ||
      editing !== null
    ) {
      return;
    }
    requestedRef.current.add(last.id);
    streamedForRef.current.delete(prevUser.id);
    requestFollowUps({ rowId: last.id, model: last.model, question: prevUser.content, answer: last.content });
  }, [rows, followUpsOn, readOnly, editing, requestFollowUps]);

  // Any new stream (send, regenerate, edit, continue, retry) aborts the request and hides the block.
  useEffect(() => {
    if (isStreaming) clearFollowUps();
  }, [isStreaming, clearFollowUps]);

  // Another chat, or New chat. Not `undefined → id`: that is the new chat getting its address,
  // which may land after its first answer completed.
  useEffect(() => {
    const prev = prevChatRef.current;
    prevChatRef.current = conversationId;
    if (prev !== undefined && prev !== conversationId) clearFollowUps();
  }, [conversationId, clearFollowUps]);

  useEffect(() => {
    if (editing !== null || branchBusy) clearFollowUps();
  }, [editing, branchBusy, clearFollowUps]);

  /**
   * Send one turn. `replace` makes it a replace (Regenerate, Edit, Retry of a saved question):
   * Core deletes the target question and everything after it. The caller has just refetched,
   * so the target and its `seq` come from saved rows (an in-flight turn has no `seq`).
   */
  const sendTurn = useCallback(
    async (opts: SendOptions): Promise<void> => {
      if (!online || (streaming && opts.force !== true) || !canSend) return;
      const { question, replace, fromComposer = false, isEdit = false } = opts;
      const attached = opts.attachments ?? [];
      const replacing = replace !== undefined;
      const chatId = chatKey;
      const wasNewChat = conversationId === undefined;
      const draftKey = makeChatDraftKey(chatId);
      if (fromComposer) {
        submissionBackupRef.current = input;
        if (draftTimerRef.current !== null) {
          clearTimeout(draftTimerRef.current);
          draftTimerRef.current = null;
        }
      }
      const composerHadFocus = fromComposer && document.activeElement === composerRef.current;

      let keepDraft = false;
      let restored = false;
      // LUM-1017: the chips of a message sent from the composer, held until Core saves the turn.
      let heldChips: AttachmentChip[] | null = null;
      const restoreComposer = (): void => {
        restored = true;
        const backup = submissionBackupRef.current;
        setInput(backup);
        void setDraft(draftKey, backup);
      };
      /** The turn was not saved: its files go back to the composer next to the text. */
      const restoreChips = (): void => {
        if (heldChips !== null) restoreChipsToComposer(heldChips);
        heldChips = null;
      };
      const releaseHeldChips = (): void => {
        if (heldChips !== null) releaseChips(heldChips);
        heldChips = null;
      };

      const userMessageId = opts.userMessageId ?? randomUuid();
      const created = Date.now();
      const baseDetail = replace?.detail ?? opts.freshDetail ?? detail;
      const body = buildChatTurnBody({
        model,
        messages: buildWireMessages({
          detail: baseDetail,
          turns: sentTurns,
          question,
          seed: activeSeed?.messages,
          replaces: replace ? { seq: replace.target.seq } : null,
        }),
        conversationId: chatId,
        userMessageId,
        afterMessageId: afterMessageIdFor(baseDetail, replace || opts.freshDetail ? null : newestTurn),
        replacesMessageId: replace?.target.messageId ?? null,
        attachmentIds: attached.map((a) => a.attachment_id),
      });
      // A turn that never got Core's ids (stopped before the first chunk) is not sent again:
      // Core either saved it, and the refetch shows it, or it did not. A replace starts from
      // the saved rows just fetched, so no earlier turn stays.
      setTurnState((prev) => ({
        chatId,
        items: replacing ? [] : (prev.chatId === chatId ? prev.items : []).filter((t) => t.assistantMessageId !== null),
      }));
      addTurn(chatId, {
        userMessageId,
        assistantMessageId: null,
        question,
        text: "",
        state: "streaming",
        sources: [],
        createdAt: created,
        replaces: replace?.target,
        attachments: attached.length > 0 ? attached : undefined,
        model: body.model,
      });
      if (fromComposer) {
        setInput("");
        noteFirstSend();
      }
      if (fromComposer && attached.length > 0) heldChips = clearChipsForSend();
      setSubmitError(null);
      setAnnouncement("");
      setStreaming(true);
      setStreamStatus(null);
      stick.attach();

      const controller = new AbortController();
      abortRef.current = controller;
      const watchdog = createStreamWatchdog({
        onQuiet: () => setStreamStatus((cur) => cur ?? STILL_WORKING_COPY),
        onIdle: () => controller.abort(new ChatIdleTimeout()),
      });
      const idled = (): boolean => controller.signal.reason instanceof ChatIdleTimeout;
      let gotIds = false;
      let retryReplace: SendOptions | null = null;
      /** The chat has an id Core knows once the first chunk arrived. */
      const savedChatId = (): string | null => (wasNewChat ? (gotIds ? chatId : null) : chatId);

      /** The send failed before Core named the turn's ids. `status` is null when no answer came. */
      const failBeforeSave = async (copy: string, status: number | null, code: string | null): Promise<void> => {
        const outcome = classifySendFailure({ replacing, gotIds: false, status, error: code });
        // The question stays in the composer (and its draft) only when it came from there.
        copy = chatFailureCopy(copy, chatDownloadingRef.current, fromComposer);
        setSubmitError(copy);
        if (outcome === "drop-and-refetch" && replace) {
          // `committed`: Core deleted the target and saved the new question; `unknown`: no reading.
          let state: "rolled-back" | "committed" | "unknown" = "rolled-back";
          if (status === null || status >= 500) {
            // No answer, or a server error that may come after `begin_turn` committed the
            // delete (VERIFY-PLAN LUM-1015): Core may or may not have committed. Look.
            const res = await detailQ.refetch();
            if (res.isError || !res.data) state = "unknown";
            else if (res.data.messages.some((m) => m.message_id === replace.target.messageId)) state = "rolled-back";
            else state = "committed";
          }
          dropTurn(chatId, userMessageId);
          if (isEdit) {
            if (state === "rolled-back") setEditing({ messageId: replace.target.messageId, text: question });
            else {
              // Keep the words, but never in a way that sends the question twice: the composer is
              // refilled only when the saved chat does not already hold the new question.
              void setDraft(draftKey, question);
              keepDraft = true;
              const saved =
                state === "committed" &&
                (await detailQ.refetch()).data?.messages.some((m) => m.message_id === userMessageId);
              if (state === "unknown" || saved !== true) setInput(question);
            }
          }
          return;
        }
        if (heldChips !== null) {
          // LUM-1017: a question with files goes back to the composer, text and chips together,
          // instead of waiting in the transcript: one more Send is the retry.
          dropTurn(chatId, userMessageId);
          restoreComposer();
          restoreChips();
          return;
        }
        // A new question Core never saved: keep it on screen with Retry; the text stays in the draft.
        patchTurn(chatId, userMessageId, { state: "unsent", errorDetail: copy });
        if (fromComposer) {
          void setDraft(draftKey, question);
          keepDraft = true;
        }
      };

      let acc = "";
      let savedAnswerId: string | null = null;
      try {
        const res = await client.fetch("/api/v1/chat/completions", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
          body: JSON.stringify(body),
          signal: controller.signal,
        });
        watchdog.headers();

        if (!res.ok) {
          const detailLiteral = await readErrorDetail(res);
          if (res.status === 409 && detailLiteral === "duplicate_message_id") {
            // This question is already saved (a double send): show what Core holds, no error.
            dropTurn(chatId, userMessageId);
            return;
          }
          if (res.status === 409 && detailLiteral === "answer_in_progress" && replace && opts.inProgressRetried !== true) {
            // Stop, then an immediate replace: Core has not saved the stopped answer yet. Wait, look again, send once more.
            dropTurn(chatId, userMessageId);
            await new Promise((r) => window.setTimeout(r, 1000));
            // Stop, or another chat opened, during the wait: do not send it.
            if (controller.signal.aborted || lastChatKeyRef.current !== chatId) return;
            const refetched = await detailQ.refetch();
            if (controller.signal.aborted || lastChatKeyRef.current !== chatId) return;
            const fresh = refetched.isError ? undefined : refetched.data;
            const target = fresh?.messages.find((m) => m.message_id === replace.target.messageId && m.role === "user");
            if (!fresh || !target) {
              setSubmitError(MESSAGE_NOT_FOUND_COPY);
              return;
            }
            retryReplace = {
              ...opts,
              userMessageId: undefined,
              replace: { target: { messageId: target.message_id, seq: target.seq }, detail: fresh },
              inProgressRetried: true,
              force: true,
            };
            return;
          }
          if (res.status === 409 && detailLiteral === "stale_history" && opts.userMessageId !== undefined) {
            // Retry of an unsent turn: the first request may have committed after we gave up.
            const fresh = (await detailQ.refetch()).data;
            if (fresh?.messages.some((m) => m.message_id === userMessageId)) {
              dropTurn(chatId, userMessageId);
              return;
            }
          }
          if (res.status === 409 && (detailLiteral === "attachment_not_ready" || detailLiteral === "attachment_failed")) {
            // Core read a file differently from the page (another tab, a retry): look again. A file
            // still being read puts the message back to waiting; one that failed shows on its chip.
            dropTurn(chatId, userMessageId);
            restoreComposer();
            restoreChips();
            recheckChips(await attachmentIdsFrom(res));
            if (detailLiteral === "attachment_failed") {
              setBlockAttempted(true);
            } else if (notReadyBounces.current < 3) {
              notReadyBounces.current += 1;
              setWaiting(true);
            } else {
              setSubmitError(humaniseChatError(res.status, detailLiteral));
            }
            return;
          }
          if (res.status === 404 && detailLiteral === "conversation_not_found" && !replacing) {
            dropTurn(chatId, userMessageId);
            restoreComposer();
            restoreChips();
            // The composer text must survive the move to a new chat (the next chat's draft would replace it).
            suppressDraftHydrateRef.current = true;
            closeDeletedChat(conversationId);
            return;
          }
          await failBeforeSave(humaniseChatError(res.status, detailLiteral), res.status, detailLiteral);
          // A non-OK status (e.g. 503 when Ollama is down) is the strongest live signal a
          // service is unavailable — reconcile the banner now.
          if (res.status !== 409 && res.status !== 404) refreshHealth();
          return;
        }

        let sawDelta = false;
        let streamError: string | null = null;
        await consumeChatStream(res.body, {
          onActivity: () => watchdog.activity(),
          onContextCitations: (citations) => {
            patchTurn(chatId, userMessageId, { sources: sourceItems(citations) });
          },
          onConversation: (meta) => {
            gotIds = true;
            savedAnswerId = meta.assistant_message_id;
            notReadyBounces.current = 0;
            // Core saved the turn, so the files are on the question for good.
            releaseHeldChips();
            patchTurn(chatId, userMessageId, { assistantMessageId: meta.assistant_message_id });
            if (wasNewChat) {
              // The chat exists now: it gets its address and shows in the list.
              void navigate(`/chat/${encodeURIComponent(meta.conversation_id)}`, { replace: true });
              void invalidateConversation(queryClient, null);
            }
          },
          onAttachments: (list) => {
            const notes = answerNotes(
              list,
              attached,
              modelsRef.current.find((m) => m.id === body.model)?.accepts_images,
            );
            if (notes.length > 0 && savedAnswerId !== null) {
              const key = savedAnswerId;
              setAnswerNotesById((prev) => ({ ...prev, [key]: notes }));
            }
          },
          onStatus: (status) => {
            setStreamStatus(status.message);
          },
          // LUM-1013: thinking is not the answer. It never reaches `acc`, the announcer or
          // `sawDelta`; it only proves the model is working (the watchdog) and fills the block.
          onModel: (model: string) => {
            // The label follows the model Core ran (a privacy fallback), not the one asked for.
            patchTurn(chatId, userMessageId, { model });
          },
          onThinking: (delta: string) => {
            watchdog.token();
            appendThinkingToTurn(chatId, userMessageId, delta);
            // With the block shown its own label already says "Thinking…"; hidden, the status
            // line is the only sign of life until the first answer text.
            if (!sawDelta) setStreamStatus(getThinkingShown() ? null : "Thinking…");
          },
          onStep: (step) => {
            appendStepToTurn(chatId, userMessageId, step);
          },
          onContext: (fit) => {
            setLongChatByChat((prev) => ({
              ...prev,
              [chatId]: worseState(prev[chatId] ?? "none", longChatState(fit)),
            }));
          },
          onDelta: (delta: string) => {
            sawDelta = true;
            acc += delta;
            watchdog.token();
            setStreamStatus(null);
            appendToTurn(chatId, userMessageId, delta);
          },
          onFinish: (reason) => {
            if (reason === "length") patchTurn(chatId, userMessageId, { cutOff: true });
          },
          onError: (msg: string) => {
            streamError = msg;
          },
        });

        // Our own timeout is checked before Stop: aborting with a reason is still `aborted`.
        if (idled()) {
          if (gotIds) {
            patchTurn(chatId, userMessageId, { state: "error", errorDetail: IDLE_TIMEOUT_COPY });
            setSubmitError(chatFailureCopy(IDLE_TIMEOUT_COPY, chatDownloadingRef.current, false));
          } else {
            await failBeforeSave(IDLE_TIMEOUT_COPY, null, null);
          }
          setAnnouncement(IDLE_TIMEOUT_COPY);
          refreshHealth();
          return;
        }

        if (controller.signal.aborted) {
          // Stop: keep the partial answer; Core saves it as "stopped". No refill — the question is saved.
          if (replacing && !gotIds) dropTurn(chatId, userMessageId);
          else patchTurn(chatId, userMessageId, { state: "aborted" });
          setAnnouncement("Answer stopped");
          return;
        }

        if (streamError !== null) {
          const detailText = humaniseStreamError(streamError);
          setSubmitError(chatFailureCopy(detailText, chatDownloadingRef.current, !gotIds && fromComposer));
          if (gotIds) patchTurn(chatId, userMessageId, { state: "error", errorDetail: detailText });
          else await failBeforeSave(detailText, null, null);
          setAnnouncement(detailText);
          // The request is the source of truth — reconcile the health banner now.
          refreshHealth();
          return;
        }

        if (!sawDelta) {
          // Core saves this as an error answer, so the question stays.
          if (gotIds) patchTurn(chatId, userMessageId, { state: "error", errorDetail: EMPTY_ANSWER_COPY });
          else {
            await failBeforeSave(EMPTY_ANSWER_COPY, null, null);
          }
          setAnnouncement(EMPTY_ANSWER_COPY);
          return;
        }

        patchTurn(chatId, userMessageId, { state: "complete" });
        setAnnouncement(`Lumogis answered: ${stripMarkdown(acc).slice(0, 200)}`);
        if (wowDismissOnSendRef.current) {
          wowDismissOnSendRef.current = false;
          void patchMeWowDismissed(client).catch(() => undefined);
        }
      } catch (err) {
        if (idled()) {
          if (gotIds) patchTurn(chatId, userMessageId, { state: "error", errorDetail: IDLE_TIMEOUT_COPY });
          else await failBeforeSave(IDLE_TIMEOUT_COPY, null, null);
          setSubmitError(
            chatFailureCopy(IDLE_TIMEOUT_COPY, chatDownloadingRef.current, !gotIds && fromComposer),
          );
          setAnnouncement(IDLE_TIMEOUT_COPY);
        } else if (controller.signal.aborted) {
          if (replacing && !gotIds) dropTurn(chatId, userMessageId);
          else patchTurn(chatId, userMessageId, { state: "aborted" });
          setAnnouncement("Answer stopped");
        } else {
          const detailText = describeError(err, { action: "get an answer" }).message;
          if (gotIds) {
            setSubmitError(chatFailureCopy(detailText, chatDownloadingRef.current, false));
            patchTurn(chatId, userMessageId, { state: "error", errorDetail: detailText });
          } else await failBeforeSave(detailText, null, null);
          refreshHealth();
        }
      } finally {
        watchdog.stop();
        releaseHeldChips();
        if (abortRef.current === controller) abortRef.current = null;
        setStreaming(false);
        setStreamStatus(null);
        // Any outcome: read the saved chat and the list again, and forget the draft.
        void invalidateConversation(queryClient, savedChatId());
        if (!restored && !keepDraft && fromComposer) void deleteDraft(draftKey);
        if (composerHadFocus) composerRef.current?.focus();
        if (retryReplace !== null) void sendTurnRef.current?.(retryReplace);
      }
    },
    [
      activeSeed,
      addTurn,
      appendStepToTurn,
      appendThinkingToTurn,
      appendToTurn,
      canSend,
      chatKey,
      clearChipsForSend,
      client,
      closeDeletedChat,
      conversationId,
      detail,
      detailQ,
      dropTurn,
      input,
      model,
      navigate,
      newestTurn,
      noteFirstSend,
      online,
      patchTurn,
      queryClient,
      recheckChips,
      refreshHealth,
      releaseChips,
      restoreChipsToComposer,
      sentTurns,
      stick,
      streaming,
    ],
  );
  sendTurnRef.current = sendTurn;

  const onSubmit = useCallback(
    async (e?: FormEvent<HTMLFormElement>): Promise<void> => {
      e?.preventDefault();
      const text = input.trim();
      if (temporary) {
        // LUM-1014: nothing is saved, no files, no draft; the hook owns the turn.
        if (text.length === 0 || !online || tmp.streaming) return;
        setInput("");
        noteFirstSend();
        stick.attach();
        await tmp.send(text);
        return;
      }
      if (text.length === 0 && chatAttachments.chips.length === 0) return;
      // LUM-1017: a file that failed must be removed or retried first; one still being read is waited for.
      if (chatAttachments.failed().length > 0) {
        setBlockAttempted(true);
        return;
      }
      if (chatAttachments.pending().length > 0) {
        setWaiting(true);
        return;
      }
      setBlockAttempted(false);
      const attached = chatAttachments.readyAttachments();
      // A message that is only files asks the obvious question; that text is saved as the question.
      const question = text.length > 0 ? text : emptyQuestion(attached.length);
      await sendTurn({ question, fromComposer: true, attachments: attached.length > 0 ? attached : undefined });
    },
    [chatAttachments, input, noteFirstSend, online, sendTurn, stick, temporary, tmp],
  );
  const submitRef = useRef(onSubmit);
  submitRef.current = onSubmit;

  // LUM-1041: a tapped suggestion is sent at once as the next question; the composer and its
  // draft stay as they are. Focus moves to the composer only after keyboard activation (the
  // pressed button is gone), so a tap does not open the phone keyboard.
  const onFollowUp = useCallback(
    (text: string, viaKeyboard: boolean) => {
      // Not while a send waits for a file: that queued message would be dropped.
      if (!online || isStreaming || !canSend || waiting) return;
      clearFollowUps();
      noteFirstSend();
      stick.attach();
      if (temporary) void tmp.send(text);
      else void sendTurn({ question: text });
      if (viaKeyboard) composerRef.current?.focus();
    },
    [canSend, clearFollowUps, isStreaming, noteFirstSend, online, sendTurn, stick, temporary, tmp, waiting],
  );

  // The message that was waiting for a file goes by itself once every file is read. A file that
  // failed meanwhile, or none left, ends the wait instead.
  useEffect(() => {
    if (!waiting) return;
    if (failedNames.length > 0) {
      setWaiting(false);
      setBlockAttempted(true);
      return;
    }
    if (pendingNames.length > 0) return;
    setWaiting(false);
    if (attachmentChips.length > 0) void submitRef.current();
  }, [waiting, failedNames.length, pendingNames.length, attachmentChips.length]);

  // After a minute of waiting, say so.
  useEffect(() => {
    if (!waiting) {
      setWaitingSlow(false);
      return;
    }
    const timer = window.setTimeout(() => setWaitingSlow(true), 60_000);
    return () => window.clearTimeout(timer);
  }, [waiting]);

  /** Refetch the saved chat; null when it cannot be read. Every replace starts here. */
  const freshChat = useCallback(async (): Promise<ConversationDetail | null> => {
    // No chat id yet (a new chat): nothing to read. A failed refetch keeps the old data in
    // react-query, which would pass for fresh: treat it as unreadable.
    if (conversationId === undefined) return null;
    const res = await detailQ.refetch();
    return res.isError ? null : (res.data ?? null);
  }, [conversationId, detailQ]);

  /** Regenerate the last answer, or Retry a failed or stopped one: the same replace. */
  const regenerate = useCallback(async (): Promise<void> => {
    if (streaming || regenerating.current) return;
    regenerating.current = true;
    try {
      const fresh = await freshChat();
      const target = fresh ? regenerateTarget(fresh.messages) : null;
      if (!fresh || !target) {
        setSubmitError(MESSAGE_NOT_FOUND_COPY);
        return;
      }
      await sendTurn({
        question: target.content,
        replace: { target: { messageId: target.message_id, seq: target.seq }, detail: fresh },
        attachments: target.attachments ?? undefined,
      });
    } finally {
      regenerating.current = false;
    }
  }, [freshChat, sendTurn, streaming]);

  const sendEdit = useCallback(
    async (messageId: string, text: string): Promise<void> => {
      const question = text.trim();
      if (question.length === 0 || streaming) return;
      setEditing(null);
      const fresh = await freshChat();
      const target = fresh?.messages.find((m) => m.message_id === messageId && m.role === "user");
      if (!fresh || !target) {
        setSubmitError(MESSAGE_NOT_FOUND_COPY);
        return;
      }
      // LUM-1017: an edited message keeps its files, and they are sent again with it. Removing one
      // while editing is not offered in v1 (attach the file again in a new message instead).
      await sendTurn({
        question,
        isEdit: true,
        replace: { target: { messageId: target.message_id, seq: target.seq }, detail: fresh },
        attachments: target.attachments ?? undefined,
      });
    },
    [freshChat, sendTurn, streaming],
  );

  /** Retry a question Core never saved: the same `user_message_id`, so it cannot be saved twice. */
  const retryUnsent = useCallback(
    async (turn: InFlightTurn): Promise<void> => {
      if (streaming) return;
      const fresh = await freshChat();
      if (fresh?.messages.some((m) => m.message_id === turn.userMessageId)) {
        // The first request committed after all: the saved copy shows, with its own controls.
        dropTurn(chatKey, turn.userMessageId);
        return;
      }
      await sendTurn({
        question: turn.question,
        userMessageId: turn.userMessageId,
        freshDetail: fresh ?? undefined,
        attachments: turn.attachments,
      });
    },
    [chatKey, dropTurn, freshChat, sendTurn, streaming],
  );

  const continueAnswer = useCallback((): void => {
    if (temporary) void tmp.send(CONTINUE_QUESTION);
    else void sendTurn({ question: CONTINUE_QUESTION });
  }, [sendTurn, temporary, tmp]);

  // --- asking again: confirm when the answer ran a write action (LUM-1014) ------------
  const askRerun = useCallback(
    (answer: { steps: MessageStep[] } | undefined, confirmLabel: string, run: () => void): void => {
      if (answer === undefined || !answerRanWrite(answer)) {
        run();
        return;
      }
      const first = answer.steps.find((st) => st.write === true && st.ran !== false);
      const label = first?.label.trim() ?? "";
      setRerun({
        confirmLabel,
        actionLabel: label === "" ? null : label.charAt(0).toLowerCase() + label.slice(1),
        run,
      });
    },
    [],
  );
  const lastAnswerRow = [...rows].reverse().find((r) => r.role === "assistant");
  const answerAfter = (questionRowId: string): DisplayMessage | undefined => {
    const i = rows.findIndex((r) => r.id === questionRowId);
    const next = i >= 0 ? rows[i + 1] : undefined;
    return next?.role === "assistant" ? next : undefined;
  };
  const requestRegenerate = (confirmLabel: "Regenerate" | "Retry"): void =>
    askRerun(lastAnswerRow, confirmLabel, () => void (temporary ? tmp.regenerate() : regenerate()));
  const requestEdit = (questionRowId: string, key: string, text: string): void =>
    askRerun(answerAfter(questionRowId), "Send edit", () => {
      if (temporary) {
        setEditing(null);
        void tmp.edit(key, text);
      } else {
        void sendEdit(key, text);
      }
    });

  /** Show another version of an edited question or a regenerated answer (LUM-1014). */
  const goToVersion = useCallback(
    async (messageId: string): Promise<void> => {
      if (conversationId === undefined || branchBusy) return;
      setBranchBusy(true);
      setSubmitError(null);
      try {
        const next = await switchBranch(client, conversationId, messageId);
        // A refetch that started before the switch must not land after it.
        await queryClient.cancelQueries({ queryKey: conversationDetailQueryKey(conversationId) });
        queryClient.setQueryData(conversationDetailQueryKey(conversationId), next);
        void invalidateConversation(queryClient, null);
      } catch (err) {
        void detailQ.refetch();
        setSubmitError(
          err instanceof ApiError && err.status === 409
            ? "Lumogis is still writing this answer. Try again in a moment."
            : "Could not switch versions. Try again.",
        );
      } finally {
        setBranchBusy(false);
      }
    },
    [branchBusy, client, conversationId, detailQ, queryClient],
  );

  // LUM-1047: thumbs. The detail cache is patched optimistically (the same cancel-then-set
  // pattern as `goToVersion`); the server's answer is written back on success so a refetch that
  // landed in between cannot leave a stale value; a failure restores the old thumb. A ref set
  // blocks a second tap before the next render.
  const ratingInFlight = useRef<Set<string>>(new Set());
  const [ratingBusyIds, setRatingBusyIds] = useState<ReadonlySet<string>>(() => new Set());
  const rateMessage = useCallback(
    async (messageId: string, next: Rating): Promise<void> => {
      if (conversationId === undefined || ratingInFlight.current.has(messageId)) return;
      ratingInFlight.current.add(messageId);
      setRatingBusyIds(new Set(ratingInFlight.current));
      const key = conversationDetailQueryKey(conversationId);
      const patch = (value: Rating): void => {
        queryClient.setQueryData<ConversationDetail>(key, (old) =>
          old === undefined
            ? old
            : { ...old, messages: old.messages.map((m) => (m.message_id === messageId ? { ...m, rating: value } : m)) },
        );
      };
      try {
        await queryClient.cancelQueries({ queryKey: key });
        const before = queryClient.getQueryData<ConversationDetail>(key);
        const previous = before?.messages.find((m) => m.message_id === messageId)?.rating ?? null;
        patch(next);
        try {
          if (next === null) {
            await clearMessageRating(client, conversationId, messageId);
            patch(null);
          } else {
            const saved = await setMessageRating(client, conversationId, messageId, next);
            patch(saved.rating);
          }
        } catch (err) {
          patch(previous);
          notifyError(describeError(err, { action: "save your rating" }));
        }
      } finally {
        // cancelQueries may have dropped an in-flight refetch; read the chat again.
        void queryClient.invalidateQueries({ queryKey: key });
        ratingInFlight.current.delete(messageId);
        setRatingBusyIds(new Set(ratingInFlight.current));
      }
    },
    [client, conversationId, queryClient],
  );

  // One read-aloud player per page: it stops when the chat changes and when the page closes.
  useEffect(() => {
    stopReadAloud();
    return () => stopReadAloud();
  }, [chatKey]);

  /** Copy the chat up to an answer into a new chat and open it (LUM-1014). */
  const forkFrom = useCallback(
    async (messageId: string): Promise<void> => {
      if (conversationId === undefined || branchBusy) return;
      setBranchBusy(true);
      setSubmitError(null);
      try {
        const forked = await forkConversation(client, conversationId, messageId);
        await invalidateConversation(queryClient, null);
        setAnnouncement("Forked into a new chat");
        void navigate(`/chat/${encodeURIComponent(forked.conversation_id)}`);
      } catch {
        setSubmitError("Could not fork this chat. Try again.");
      } finally {
        setBranchBusy(false);
      }
    },
    [branchBusy, client, conversationId, navigate, queryClient],
  );

  useChatKeyboard({
    streaming: isStreaming,
    onStop: temporary ? tmp.stop : cancelStream,
    onNewChat: () => void handleNewChat(),
  });

  // The composer takes focus when a chat opens, except on a phone (it would raise the keyboard).
  useEffect(() => {
    const coarse = typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse)").matches;
    if (!coarse) composerRef.current?.focus();
  }, [chatKey]);

  const historyNoteId = "lumogis-chat-history-note";

  const dropZone = useChatDropZone({ enabled: !readOnly && !temporary, onFiles: addFiles });
  const selectedModel = models.find((m) => m.id === model);
  // Only a model that says it cannot see photos gets the hint; an older server says nothing.
  const showBlindHint =
    selectedModel?.accepts_images === false && attachmentChips.some((c) => c.isImage || c.info?.kind === "image");
  const showBlock = blockAttempted && failedNames.length > 0;

  const attachmentsSlot =
    attachmentChips.length > 0 ? (
      <div className="flex flex-col gap-0.5">
        <AttachmentChips
          chips={attachmentChips}
          onRemove={chatAttachments.remove}
          onRetry={chatAttachments.retry}
        />
        {waiting ? (
          <div role="status" className="flex flex-wrap items-center gap-x-2 px-2 text-xs text-muted-foreground">
            <span>{waitingLabel(pendingNames)}</span>
            {waitingSlow ? <span>{WAITING_SLOW}</span> : null}
            <Button type="button" variant="ghost" size="xs" onClick={() => setWaiting(false)}>
              {CANCEL_LABEL}
            </Button>
          </div>
        ) : null}
        {showBlock ? (
          <p role="alert" className="m-0 px-2 text-xs text-destructive">
            {removeOrRetryLabel(failedNames[0]!)}
          </p>
        ) : null}
        {showBlindHint ? <p className="m-0 px-2 text-xs text-muted-foreground">{BLIND_MODEL_HINT}</p> : null}
      </div>
    ) : undefined;

  // LUM-1048 (item 10): "+" opens the Add sheet (Camera, Photos, Files) on a touch screen
  // and a small menu (Photos, Files) with a mouse. Every path still calls `addFiles`.
  const attachButton = <AddMenu limits={limits} onFiles={addFiles} />;

  const composer = (
    <ChatComposer
      value={input}
      onChange={(next) => {
        // LUM-1041: the first keystroke aborts an in-flight follow-up request (shown ones stay).
        if (next !== input) cancelFollowUps();
        setInput(next);
        schedulePersistDraft(next);
      }}
      onSubmit={() => void onSubmit()}
      streaming={isStreaming}
      onStop={() => (temporary ? tmp.stop() : cancelStream())}
      sendDisabled={!online || !canSend}
      describedBy={showSavedNote ? historyNoteId : undefined}
      textareaRef={composerRef}
      // LUM-993 Decision 16: the microphone appears only while a speech engine runs.
      voiceTranscribe={
        shell?.voice_available === true ? (blob) => transcribeVoice(client, blob).then((r) => r.text) : undefined
      }
      attachmentsSlot={temporary ? undefined : attachmentsSlot}
      attachButton={temporary ? undefined : attachButton}
      attachmentCount={temporary ? 0 : attachmentChips.length}
      onPasteFiles={temporary ? undefined : addFiles}
      modelSlot={
        <ModelChip
          models={models}
          value={model}
          onChange={(id) => setModel(chatKey, id)}
          disabled={isStreaming}
          error={modelError}
          onRetry={() => void refreshModels()}
        />
      }
      maxRows={8}
    />
  );

  const footer = (
    <>
      {catalogHasPrivacyBlock(models) ? <PrivacyBlockedHint surface="picker" /> : null}
      <PersonalInstructionsHint />
      {temporary ? <p className="m-0 text-center text-xs text-muted-foreground">{TEMPORARY_ATTACH_OFF}</p> : null}
      {showSavedNote ? (
        <p id={historyNoteId} className="m-0 flex items-center justify-center gap-0.5 text-center text-xs text-muted-foreground">
          {help.chat.history}
          <InfoTip about="chat history" docs={pageDocs("chat")}>
            {help.chat.historyAbout}
          </InfoTip>
        </p>
      ) : null}
      {/* Keyboard hints mean nothing on a touch screen: shown for a mouse and keyboard only. */}
      <p className="m-0 hidden text-center text-xs text-muted-foreground [@media(hover:hover)_and_(pointer:fine)]:block">
        {help.chat.keyboard}
      </p>
    </>
  );

  // LUM-1048: one list component, in the shell's sidebar (desktop, expanded) or in the
  // Chats drawer (phone, or a collapsed sidebar). The page keeps owning the handlers.
  const renderChatList = (variant: "sidebar" | "drawer") => (
    <ChatListPanel
      variant={variant}
      client={client}
      activeId={conversationId ?? null}
      temporaryActive={temporary}
      onOpen={(id) => {
        setChatsOpen(false);
        void handleOpenChat(id);
      }}
      onDeleted={handleDeleted}
      onNewChat={() => {
        void handleNewChat();
        setChatsOpen(false);
      }}
      onTemporaryChat={() => {
        void handleTemporaryChat();
        setChatsOpen(false);
      }}
      onSearch={() => {
        setChatsOpen(false);
        // LUM-1049 points this at chat search; until then it opens the Search page.
        void navigate("/search");
      }}
      accountLabel={shell?.account_label ?? signedIn?.email ?? undefined}
      onAccount={() => {
        setChatsOpen(false);
        void navigate("/settings/profile");
      }}
    />
  );

  // LUM-993 Decision 8 as amended by LUM-1009 D15: below an empty chat's composer, the
  // suggestion chips always (documents-based when there are documents and entities,
  // general starters otherwise), plus the library card when the library is empty — chips
  // first. While the chat model is still downloading, one line says so above the chips.
  const emptyRegion = (
    <>
      {chatDownloading ? <ModelDownloadStatus variant="line" /> : null}
      <WowGate libraryEmpty={libraryEmpty} onPrefillComposer={applyComposerPrefill} />
      {libraryEmpty ? <ChatLibraryEmptyState /> : null}
    </>
  );

  const longChat = longChatByChat[chatKey] ?? "none";
  const showLongChatNotice =
    conversationId !== undefined && !readOnly && longChat !== "none" && !dismissedLongChat.has(chatKey) && !streaming;

  const bottom = (
    <div className="mx-auto flex w-full max-w-(--lumogis-page-w) flex-col gap-2 pt-2">
      {submitError !== null ? <ChatError message={submitError} /> : null}
      {showLongChatNotice ? (
        <LongChatNotice
          client={client}
          conversationId={conversationId}
          state={longChat}
          onSeed={(seedMessages) => startNewChat({ seed: seedMessages, skipSummarise: true })}
          onPlainNewChat={() => startNewChat({ skipSummarise: true })}
          onNewChat={() => startNewChat()}
          onDismiss={() => setDismissedLongChat((prev) => new Set(prev).add(chatKey))}
        />
      ) : null}
      {readOnly ? null : composer}
      {footer}
    </div>
  );

  return (
    // data-slot opts the page into the scoped reset (ui.css): no browser button and
    // textarea defaults inside it (LUM-993).
    <div
      className="relative flex h-full min-h-0"
      data-testid="chat-page"
      data-slot="chat-page"
      onDragEnter={dropZone.handlers.onDragEnter}
      onDragOver={dropZone.handlers.onDragOver}
      onDragLeave={dropZone.handlers.onDragLeave}
      onDrop={dropZone.handlers.onDrop}
    >
      {dropZone.dragging ? (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 z-20 flex items-center justify-center rounded-xl border-2 border-dashed border-primary bg-background/80 text-sm font-medium text-foreground"
          data-testid="chat-drop-overlay"
        >
          {DROP_TO_ATTACH}
        </div>
      ) : null}
      {sidebarSlot !== null && chatsInSidebar ? createPortal(renderChatList("sidebar"), sidebarSlot) : null}

      <section aria-label="Chat" className="flex min-w-0 flex-1 flex-col">
        <ChatTopBar
          client={client}
          title={temporary ? "Temporary chat" : (detail?.title ?? "New chat")}
          conversationId={conversationId}
          temporary={temporary}
          readOnly={readOnly}
          canShare={detail?.can_share === true && detail.is_owner !== false}
          pinned={detail?.pinned === true}
          exportInput={
            rows.length > 0 && !readOnly
              ? {
                  messages: temporary ? toExportMessages(tmpTurns) : savedToExportMessages(detail?.messages ?? []),
                  catalog: models,
                }
              : undefined
          }
          onNewChat={() => void handleNewChat()}
          onDeleted={handleDeleted}
          hideChatsButton={chatsInSidebar}
          chatsSheet={
            <Sheet open={chatsOpen} onOpenChange={setChatsOpen}>
              <SheetTrigger
                render={
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    className="rounded-full border border-border bg-card shadow-sm"
                    aria-label="Chats"
                  />
                }
              >
                <PanelLeft aria-hidden="true" />
              </SheetTrigger>
              <SheetContent side="left" className="w-[85%] max-w-xs gap-0 p-0">
                <SheetHeader>
                  <SheetTitle>Chats</SheetTitle>
                </SheetHeader>
                {renderChatList("drawer")}
              </SheetContent>
            </Sheet>
          }
        />

        {temporary ? <TemporaryChatBanner /> : null}

        <ServiceDegradationBanner health={serviceHealth} />

        {/* One transcript element for the life of the page: a live region that
            appears already holding content is often not announced, so the first
            message must arrive in a region that was already there (LUM-993). */}
        {/* One announcement per finished answer; the transcript itself is not live, so a
            streaming answer is not read out token by token (LUM-1015). */}
        <div role="status" aria-live="polite" className="sr-only" data-testid="chat-announcer">
          {announcement}
        </div>
        {/* Empty, it takes no height, so ChatHome is centred in the whole chat region (LUM-1048). */}
        <div className={threadEmpty ? "relative flex min-h-0 flex-col" : "relative flex min-h-0 flex-1 flex-col"}>
        <div
          ref={scrollRef}
          role="region"
          aria-busy={isStreaming}
          aria-label="Conversation transcript"
          tabIndex={threadEmpty ? undefined : 0}
          className={threadEmpty ? "sr-only" : "min-h-0 flex-1 overflow-y-auto overscroll-y-contain"}
        >
          {/* Always mounted, so the stick-to-bottom observer is attached from the first message. */}
          <div ref={contentRef} className={threadEmpty ? undefined : "mx-auto flex w-full max-w-(--lumogis-page-w) flex-col gap-5 px-1 py-4"}>
            {threadEmpty ? null : (
              <>
              {opening ? (
                <LoadingPlaceholder label="Opening chat…">
                  <SkeletonText lines={3} />
                </LoadingPlaceholder>
              ) : null}
              {detailFailed ? (
                <Alert variant="destructive">
                  <TriangleAlert aria-hidden="true" />
                  <AlertDescription className="flex flex-wrap items-center gap-2">
                    Could not open this chat.
                    <Button type="button" variant="outline" size="sm" onClick={() => void detailQ.refetch()}>
                      Try again
                    </Button>
                  </AlertDescription>
                </Alert>
              ) : null}
              {readOnly && detail !== undefined ? (
                <section aria-label="Shared chat summary" className="flex flex-col gap-3 rounded-xl border border-border p-4" data-testid="shared-chat-summary">
                  <p className="m-0 text-xs text-muted-foreground">
                    Shared with your household. You can read its summary here; the conversation stays with whoever started it.
                  </p>
                  <h2 className="m-0 text-base font-medium">{detail.title}</h2>
                  <div className="text-sm leading-6">
                    <AnswerText text={detail.shared_summary ?? detail.summary} />
                  </div>
                  {continueError !== null ? <p role="alert" className="m-0 text-sm text-destructive">{continueError}</p> : null}
                  <div>
                    <Button type="button" size="sm" onClick={() => void handleContinueInNewChat()}>
                      Continue in a new chat
                    </Button>
                  </div>
                </section>
              ) : null}
              {rows.map((m, idx) => {
                const key = temporary ? m.id : m.messageId;
                const prev = idx > 0 ? rows[idx - 1] : undefined;
                // Arrows: an edited question carries them; regenerated answers carry them on the answer.
                let branch: BubbleControls["branch"] = null;
                if (!temporary && m.kind === "saved" && !readOnly) {
                  const own = m.role === "user" && m.siblings && m.siblings.length > 1 && m.siblingsDiffer === true;
                  const viaQuestion =
                    m.role === "assistant" &&
                    prev !== undefined &&
                    prev.role === "user" &&
                    prev.kind === "saved" &&
                    (prev.siblings?.length ?? 0) > 1 &&
                    prev.siblingsDiffer !== true;
                  const src = own ? m : viaQuestion ? prev : undefined;
                  if (src?.siblings) {
                    const at = src.siblings.indexOf(src.messageId ?? "");
                    if (at >= 0) {
                      branch = {
                        index: at + 1,
                        count: src.siblings.length,
                        label: own ? "Version" : "Answer",
                        previous: src.siblings[at - 1] ?? null,
                        next: src.siblings[at + 1] ?? null,
                      };
                    }
                  }
                }
                return (
                  <MessageBubble
                    key={m.id}
                    message={m}
                    models={models}
                    statusNote={m.status === "streaming" ? (temporary ? tmp.streamStatus : streamStatus) : null}
                    controls={{
                      canChange: canChange && m.status !== "streaming",
                      isLastAssistant: m.id === lastAssistantId,
                      followUps:
                        m.id === lastAssistantId &&
                        m.status === "complete" &&
                        !m.cutOff &&
                        canChange &&
                        editing === null &&
                        followUpsOn
                          ? followUpsFor(m.id)
                          : null,
                      onFollowUp,
                      editable: temporary ? m.role === "user" && !m.unsent : m.kind === "saved",
                      editing: editing !== null && key !== null && editing.messageId === key ? editing : null,
                      showEditWarning: m.role === "user" && (temporary ? m.id : m.messageId) !== (temporary ? lastUserRowId : lastUserId),
                      editWarning: temporary ? EDIT_WARNING_COPY : EDIT_KEEPS_BOTH_COPY,
                      alwaysWarn: !temporary,
                      branch,
                      branchBusy,
                      onBranch: (to) => void goToVersion(to),
                      canFork:
                        !temporary &&
                        !readOnly &&
                        m.kind === "saved" &&
                        m.role === "assistant" &&
                        isFinalStatus(m.status) &&
                        canChange,
                      onFork: () => m.messageId !== null && void forkFrom(m.messageId),
                      canRate:
                        !temporary &&
                        !readOnly &&
                        m.kind === "saved" &&
                        m.role === "assistant" &&
                        m.content.trim().length > 0 &&
                        isFinalStatus(m.status),
                      ratingBusy: m.messageId !== null && ratingBusyIds.has(m.messageId),
                      onRate: (next) => m.messageId !== null && void rateMessage(m.messageId, next),
                      onRegenerate: () =>
                        requestRegenerate(m.status === "error" || m.status === "stopped" || m.cutOff ? "Retry" : "Regenerate"),
                      onContinue: continueAnswer,
                      onEdit: () => key !== null && setEditing({ messageId: key, text: m.content }),
                      onEditSend: (text) => key !== null && requestEdit(m.id, key, text),
                      onEditCancel: () => setEditing(null),
                      onRetryUnsent: () => {
                        if (temporary) {
                          void tmp.retry();
                          return;
                        }
                        const t = turns.find((x) => x.userMessageId === m.id);
                        if (t) void retryUnsent(t);
                      },
                    }}
                  />
                );
              })}
              </>
            )}
          </div>
        </div>
        {threadEmpty || stick.atBottom ? null : (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="absolute bottom-2 left-1/2 -translate-x-1/2 rounded-full shadow-sm"
            aria-label="Jump to latest"
            onClick={stick.jumpToLatest}
          >
            <ArrowDown aria-hidden="true" />
            Jump to latest
          </Button>
        )}
        </div>
        {threadEmpty ? (
          <ChatHome
            composer={
              <div className="flex flex-col gap-2">
                {composer}
                {submitError !== null ? <ChatError message={submitError} /> : null}
                {footer}
              </div>
            }
            below={temporary ? undefined : emptyRegion}
          />
        ) : (
          bottom
        )}
      </section>
      <AlertDialog open={rerun !== null} onOpenChange={(open) => !open && setRerun(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Run this again?</AlertDialogTitle>
            <AlertDialogDescription>
              {rerun?.actionLabel ? `This answer ${rerun.actionLabel}.` : "This answer ran an action."} Asking again may
              make Lumogis do it again. In Ask mode it still asks you first.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                const go = rerun?.run;
                setRerun(null);
                go?.();
              }}
            >
              {rerun?.confirmLabel ?? "Regenerate"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      {dialog}
    </div>
  );
}

function ChatError({ message }: { message: string }): JSX.Element {
  return (
    <Alert variant="destructive">
      <TriangleAlert aria-hidden="true" />
      <AlertDescription>{message}</AlertDescription>
    </Alert>
  );
}

interface BubbleControls {
  /** This member can change the chat now: writable, not streaming, online. */
  canChange: boolean;
  isLastAssistant: boolean;
  /** LUM-1041: suggested follow-ups under the latest complete answer, or null. */
  followUps: string[] | null;
  onFollowUp(text: string, viaKeyboard: boolean): void;
  /** The question can be edited (a saved question, or a finished question of a temporary chat). */
  editable: boolean;
  /** What the edit box says about the earlier version (LUM-1014). */
  editWarning: string;
  /** Show the note on every question (saved chats keep both versions), not only earlier ones. */
  alwaysWarn: boolean;
  /** The "‹ 2/3 ›" switcher for this row's versions, or null. */
  branch: {
    index: number;
    count: number;
    label: "Version" | "Answer";
    previous: string | null;
    next: string | null;
  } | null;
  branchBusy: boolean;
  onBranch(messageId: string): void;
  canFork: boolean;
  onFork(): void;
  /** LUM-1047: thumbs show only on a finished saved answer of a writable, saved chat. */
  canRate: boolean;
  ratingBusy: boolean;
  onRate(next: Rating): void;
  /** Set when this saved question is being edited. */
  editing: { messageId: string; text: string } | null;
  /** The question is not the last one, so editing it replaces later replies. */
  showEditWarning: boolean;
  onRegenerate(): void;
  onContinue(): void;
  onEdit(): void;
  onEditSend(text: string): void;
  onEditCancel(): void;
  onRetryUnsent(): void;
}

function MessageBubble({
  message,
  models,
  statusNote = null,
  controls,
}: {
  message: DisplayMessage;
  /** The model catalog, for the label under an answer (LUM-1013). */
  models: ModelDescriptor[];
  /** Transient status shown while the assistant bubble is still empty (LUM-876). */
  statusNote?: string | null;
  controls: BubbleControls;
}): JSX.Element {
  const isAssistant = message.role === "assistant";
  const isUser = message.role === "user";
  const status = message.status;
  const hasText = message.content.trim().length > 0;
  const { copied, failed: copyFailed, copy, copyRich } = useCopyToClipboard();
  const answerRef = useRef<HTMLDivElement>(null);
  const when = useMemo(() => formatMessageTime(message.createdAt, Date.now()), [message.createdAt]);
  const localVoice = useLocalVoiceAvailable();
  const reader = useReadAloud(message.id);
  // LUM-1047 (P5): on touch, a long press or a tap on your own message shows its Copy / Edit
  // row. iOS may cancel a long press on selectable text, so the tap is the guaranteed path.
  const [revealed, setRevealed] = useState(false);
  const scopeRef = useRef<HTMLElement>(null);
  const lastPointer = useRef<string>("mouse");
  const longPressFired = useRef(false);
  const longPress = useLongPress(() => {
    longPressFired.current = true;
    setRevealed(true);
  });
  useEffect(() => {
    if (!revealed) return;
    const timer = window.setTimeout(() => setRevealed(false), 6000);
    const away = (e: Event): void => {
      const target = e.target as Element | null;
      if (target?.closest("[data-reveal-scope]") === scopeRef.current) return;
      setRevealed(false);
    };
    document.addEventListener("pointerdown", away);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("pointerdown", away);
    };
  }, [revealed]);
  const retryLabel = isAssistant && (status === "error" || status === "stopped" || message.cutOff);
  // LUM-993: your messages sit in a soft bubble on the right; Lumogis's answers
  // are plain text across the column, like the chat apps people know.
  return (
    <article
      ref={scopeRef}
      data-reveal-scope=""
      aria-label={`${message.role} message`}
      data-status={isAssistant ? status : undefined}
      className={cn("group flex flex-col gap-1", isUser ? "items-end" : "items-start")}
    >
      {/* Quiet header: no names (the side and the bubble say who wrote it), only the time. */}
      <header className={cn("flex items-baseline gap-2 text-[11px] text-muted-foreground", isUser && "justify-end")}>
        {message.createdAt > 0 ? (
          <time dateTime={new Date(message.createdAt).toISOString()} title={when.full}>
            {when.label}
          </time>
        ) : null}
        {isAssistant && status === "error" ? (
          <span className="rounded-full border border-destructive/40 px-2 py-0.5 text-destructive" data-testid="status-badge">
            Couldn&apos;t answer
          </span>
        ) : null}
        {isUser && message.unsent ? (
          <span className="rounded-full border border-destructive/40 px-2 py-0.5 text-destructive" data-testid="status-badge">
            Not sent
          </span>
        ) : null}
      </header>
      {isAssistant ? (
        <ThinkingBlock text={message.thinking ?? ""} streaming={status === "streaming"} answerStarted={hasText} />
      ) : null}
      {isUser && controls.editing !== null ? (
        <EditQuestion
          initialText={controls.editing.text}
          showWarning={controls.alwaysWarn || controls.showEditWarning}
          warning={controls.editWarning}
          onSend={controls.onEditSend}
          onCancel={controls.onEditCancel}
        />
      ) : isAssistant && status === "stopped" && !hasText ? null : (
        <div
          className={cn(
            "text-sm leading-6 break-words",
            // Your text as typed; Lumogis's answers are formatted (AnswerText).
            isUser ? "max-w-[85%] rounded-2xl bg-muted px-4 py-2 whitespace-pre-wrap" : "w-full",
            // A saved error answer ends with the error line the user saw.
            isAssistant && status === "error" && (message.errorDetail === undefined ? "text-destructive" : "text-muted-foreground"),
          )}
          {...(isUser && controls.editing === null
            ? {
                ...longPress,
                onPointerDown: (e: React.PointerEvent) => {
                  // A long press that ended in pointercancel (iOS) sends no click: do not let a stale
                  // flag swallow the next tap.
                  longPressFired.current = false;
                  lastPointer.current = e.pointerType;
                  longPress.onPointerDown(e);
                },
                onClick: () => {
                  // A long press that fired already revealed the row; its click must not hide it again.
                  if (longPressFired.current) {
                    longPressFired.current = false;
                    return;
                  }
                  if (lastPointer.current === "touch" || lastPointer.current === "pen") setRevealed((r) => !r);
                },
              }
            : {})}
        >
          {isAssistant && status === "streaming" && !hasText ? (
            <>
              <span
                className="inline-flex items-center gap-1 py-2"
                role="status"
                aria-label="Lumogis is typing"
                data-testid="chat-typing-indicator"
              >
                <span className="size-1.5 animate-pulse rounded-full bg-muted-foreground" aria-hidden="true" />
                <span className="size-1.5 animate-pulse rounded-full bg-muted-foreground [animation-delay:150ms]" aria-hidden="true" />
                <span className="size-1.5 animate-pulse rounded-full bg-muted-foreground [animation-delay:300ms]" aria-hidden="true" />
              </span>
              {statusNote !== null ? (
                <span className="ml-2 text-xs text-muted-foreground" role="status" data-testid="chat-stream-status">
                  {statusNote}
                </span>
              ) : null}
            </>
          ) : (
            <>
              {isAssistant ? (
                status === "error" && !hasText && message.errorDetail === undefined ? (
                  FAILED_ANSWER_COPY
                ) : (
                  <AnswerText text={message.content} rootRef={answerRef} />
                )
              ) : (
                message.content
              )}
              {isAssistant && status === "streaming" && (
                <span aria-hidden="true" className="ml-0.5 inline-block animate-pulse text-accent-text">▍</span>
              )}
            </>
          )}
        </div>
      )}
      {isUser && message.attachments !== undefined && message.attachments.length > 0 ? (
        <MessageAttachments items={message.attachments} />
      ) : null}
      {isAssistant && status !== "streaming" && status !== "error" && message.sources.length > 0 && (
        <SourcePills items={message.sources} />
      )}
      {isAssistant && status !== "streaming" && message.notes !== undefined
        ? message.notes.map((note) => (
            <p key={note} className="m-0 text-xs text-muted-foreground" role="status" data-testid="chat-attachment-note">
              {note}
            </p>
          ))
        : null}
      {isAssistant && status !== "streaming" ? (
        <AnswerFooter steps={message.steps} />
      ) : null}
      {isAssistant && status === "error" && message.errorDetail !== undefined && (
        <p className="m-0 text-sm text-destructive" role="status">
          {message.errorDetail}
        </p>
      )}
      {isAssistant && status === "stopped" && (
        <p className="m-0 text-xs text-muted-foreground" role="status">
          {STOPPED_COPY}
        </p>
      )}
      {isUser && controls.branch !== null && controls.editing === null ? (
        <BranchSwitcher
          index={controls.branch.index}
          count={controls.branch.count}
          label={controls.branch.label}
          disabled={!controls.canChange || controls.branchBusy}
          onPrevious={() => controls.branch?.previous && controls.onBranch(controls.branch.previous)}
          onNext={() => controls.branch?.next && controls.onBranch(controls.branch.next)}
        />
      ) : null}
      {controls.editing === null && status !== "streaming" ? (
        <MessageActions
          role={isAssistant ? "assistant" : "user"}
          copied={copied}
          copyFailed={copyFailed}
          canCopy={hasText}
          onCopy={() => {
            // Answers keep their formatting (the rendered DOM); a stopped or failed answer has no
            // rendered block, so it copies as plain text. Your own message is plain text with
            // line breaks. Both keep the Markdown / typed text as `text/plain`.
            if (isAssistant && answerRef.current !== null) {
              void copyRich(answerHtmlFrom(answerRef.current), message.content);
            } else if (isUser) {
              void copyRich(plainHtmlFrom(message.content), message.content);
            } else {
              void copy(message.content);
            }
          }}
          unsent={message.unsent}
          revealed={revealed}
          modelText={isAssistant ? modelLabel(message.model, models) : null}
          readAloud={
            isAssistant && hasText && isFinalStatus(status)
              ? {
                  available: localVoice,
                  speaking: reader.speaking,
                  onToggle: () => {
                    if (reader.speaking) reader.stop();
                    else if (answerRef.current !== null) reader.start(answerRef.current);
                  },
                }
              : undefined
          }
          rating={
            isAssistant && controls.canRate
              ? { value: message.rating, busy: controls.ratingBusy, onChange: controls.onRate }
              : undefined
          }
          canRegenerate={message.unsent || (isAssistant && controls.canChange && controls.isLastAssistant)}
          regenerateLabel={message.unsent || retryLabel ? "Retry" : "Regenerate"}
          onRegenerate={message.unsent ? controls.onRetryUnsent : controls.onRegenerate}
          canEdit={isUser && controls.editable && controls.canChange}
          onEdit={controls.onEdit}
          canContinue={message.cutOff && controls.canChange && controls.isLastAssistant}
          onContinue={controls.onContinue}
          cutOff={message.cutOff}
          canFork={controls.canFork}
          onFork={controls.onFork}
          answerBranch={
            isAssistant && controls.branch !== null ? (
              <BranchSwitcher
                index={controls.branch.index}
                count={controls.branch.count}
                label={controls.branch.label}
                disabled={!controls.canChange || controls.branchBusy}
                onPrevious={() => controls.branch?.previous && controls.onBranch(controls.branch.previous)}
                onNext={() => controls.branch?.next && controls.onBranch(controls.branch.next)}
              />
            ) : undefined
          }
        />
      ) : null}
      {controls.followUps !== null && controls.followUps.length > 0 ? (
        <FollowUps items={controls.followUps} onPick={controls.onFollowUp} />
      ) : null}
    </article>
  );
}

interface ModelCatalogResult {
  models: ModelDescriptor[];
  /** LUM-1061: the household default (`default_model_id`); apply with `pickStartModel`. */
  defaultModelId: string | null;
  modelError: string | null;
  refreshModels(): Promise<void>;
}

export function useModelCatalog(client: ApiClient): ModelCatalogResult {
  const [models, setModels] = useState<ModelDescriptor[]>([]);
  const [defaultModelId, setDefaultModelId] = useState<string | null>(null);
  const [modelError, setModelError] = useState<string | null>(null);
  const refreshModels = useCallback(async (): Promise<void> => {
    setModelError(null);
    try {
      const res = await client.getJson<ModelsResponse>("/api/v1/models");
      setModels(res.models);
      setDefaultModelId(res.default_model_id ?? null);
    } catch (err) {
      setModelError(describeError(err, { action: "load the models" }).message);
      setModels([]);
      setDefaultModelId(null);
    }
  }, [client]);

  useEffect(() => {
    void refreshModels();
  }, [refreshModels]);

  return useMemo(
    () => ({ models, defaultModelId, modelError, refreshModels }),
    [models, defaultModelId, modelError, refreshModels],
  );
}

/** The attachment ids Core named in a 409 (`detail.attachment_ids`); none when it named none. */
async function attachmentIdsFrom(res: Response): Promise<string[]> {
  try {
    const body = (await res.clone().json()) as { detail?: { attachment_ids?: unknown } };
    const ids = body?.detail?.attachment_ids;
    return Array.isArray(ids) ? ids.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}
