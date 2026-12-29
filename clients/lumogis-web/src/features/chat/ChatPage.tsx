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
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { createPortal } from "react-dom";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";

import { patchMeWowDismissed } from "../../api/meWow";
import { useAuth, useUser } from "../../auth/AuthProvider";
import { ChatComposer } from "../../components/ChatComposer";
import { transcribeVoice } from "../../api/voice";
import { Button, buttonVariants } from "../../components/ui/button";
import { Alert, AlertDescription } from "../../components/ui/alert";
import { useChatsInSidebar, useSidebarSlot } from "../../components/shell/SidebarSlot";
import { AddMenu } from "../../components/AddMenu";
import { InfoTip } from "../../components/page/InfoTip";
import { LoadingPlaceholder, SkeletonText } from "../../components/page/LoadingState";
import { useConfirm } from "../../components/page/ConfirmDialog";
import { describeError } from "../../copy/errors";
import { help } from "../../copy/help";
import { useShellState } from "../../api/meShell";
import { ArrowDown, BookOpenText, FolderOpen, Globe, TriangleAlert, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { AnswerText } from "./AnswerText";
import { stripMarkdown } from "./markdownTokens";
import { pickAfterMissingModel, pickStartModel } from "./startModel";
import { MessageActions } from "./MessageActions";
import { EDIT_KEEPS_BOTH_COPY, EDIT_WARNING_COPY, EditQuestion } from "./EditQuestion";
import { BranchSwitcher } from "./BranchSwitcher";
import { ChatTopBar } from "./ChatTopBar";
import { savedToExportMessages } from "./exportChat";
import { formatMessageTime } from "./messageTime";
import { answerHtmlFrom, plainHtmlFrom } from "./richCopy";
import { stopReadAloud, useLocalVoiceAvailable, useReadAloud } from "./useReadAloud";
import { useVoiceSend } from "./useVoiceSend";
import { VoiceModeSheet } from "../voice/VoiceModeSheet";
import { useVoiceMode } from "../voice/useVoiceMode";
import type { VoiceTurnSink } from "../voice/voiceLoop";
import { VOICE_BUSY, VOICE_CANNOT_SEND, VOICE_OFFLINE, VOICE_SEND_FAILED_COPY } from "../../copy/voice";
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
import { AnswerLine } from "./AnswerLine";
import { CameraPictures } from "./CameraPictures";
import { picturesOf } from "./picturesOf";
import { ThinkingBlock } from "./ThinkingBlock";
import { AnswerFooter } from "./AnswerFooter";
import { FactsUsed } from "./FactsUsed";
import type { UsedFact } from "../../api/facts";
import { LongChatNotice } from "./LongChatNotice";
import { WeeklyOnlineLine } from "./WeeklyOnlineLine";
import { answerRanWrite, longChatState, modelLabel, routeText, worseState, type LongChatState } from "./answerMeta";
import { getThinkingShown } from "../../design/thinkingShown";
import { useCopyToClipboard } from "../../hooks/useCopyToClipboard";
import { useStickToBottom } from "./useStickToBottom";
import { useOpenAtMessage } from "./useOpenAtMessage";
import { chatHref } from "./useChatSearch";
import { ChatsDrawer } from "./ChatsDrawer";
import { LibraryPicker } from "./LibraryPicker";
import { ProjectChatLabel } from "../projects/ProjectChatLabel";
import { ArchivedChatLine } from "./ArchivedChatLine";
import { LIBRARY_PICKER_TITLE } from "../projects/copy";
import { useChatKeyboard } from "./useChatKeyboard";
import { ChatIdleTimeout, createStreamWatchdog } from "./streamWatchdog";
import {
  CHAT_DELETED_COPY,
  EMPTY_ANSWER_COPY,
  IDLE_TIMEOUT_COPY,
  MESSAGE_NOT_FOUND_COPY,
  STALE_HISTORY_COPY,
  STILL_WORKING_COPY,
  chatFailureCopy,
  humaniseChatError,
  humaniseStreamError,
  readErrorDetail,
} from "./chatErrors";
import { AttachmentChips } from "./attachments/AttachmentChips";
import {
  alreadySentRemoved,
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
import { AUTO_ONLINE_ONLY_HINT, ModelChip } from "./ModelChip";
import { withCleanedModels } from "./cleaned/cleanedModels";
import { sendRefusedCopy } from "./cleaned/cleanedWords";
import { OnlinePreviewDialog } from "./cleaned/OnlinePreviewDialog";
import { SentTextDialog } from "./cleaned/SentTextDialog";
import { ChatFactOffers, FactOffersLine } from "../_shared/FactOffers";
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
import type { ChatMessageDTO, ChatRole, ChatRoute, EntryRef, MessageStep } from "../../api/chat";
import { ANSWERED_BY_CORE, type ChatProposal, type ChatReminderCard } from "../../api/chat";
import type { MessageAttachment } from "../../api/chatAttachments";
import { sendCleaned, type ApprovedText, type CleanedAsk } from "../../api/cleanedChat";
import { ApiError, type ApiClient } from "../../api/client";
import {
  continueConversation,
  clearMessageRating,
  forkConversation,
  moveToProject,
  requestChatSummary,
  setMessageRating,
  switchBranch,
  type ActiveResearch,
  type ActiveSearch,
  type ConversationDetail,
  type ConversationMessage,
} from "../../api/conversations";
import { AUTO_MODEL_ID, isAutoModel, type ModelDescriptor, type ModelsResponse } from "../../api/models";
import {
  DRAFT_MAX_CHARS,
  deleteDraft,
  getDraft,
  makeChatDraftKey,
  prependDraft,
  setDraft,
} from "../../pwa/drafts";
import { useOnlineStatus } from "../../pwa/useOnlineStatus";
import { consumeChatStream } from "./ChatStream";
import { ReminderCard } from "../reminders/ReminderCard";
import { ProposalCard } from "./ProposalCard";
import { MarketSearchLine } from "./MarketSearchLine";
import { ResearchLine } from "./ResearchLine";
import { sourceItems, webSourceItems, type SourceItem } from "./sourceNames";
import { ChatListPanel } from "./ConversationSidebar";
import {
  afterMessageIdFor,
  answerResearched,
  answerSearchedWeb,
  buildChatTurnBody,
  buildWireMessages,
  classifySendFailure,
  isFinalStatus,
  neverSaved,
  regenerateTarget,
  savedAfterAll,
  visibleSavedRows,
  withSavedIds,
  type InFlightTurn,
  type ReplaceTarget,
} from "./chatTurn";
import { wireHistory } from "./temporaryThread";
import { uploadLegacyThreads } from "./legacyThreadUpload";
import { lookForTurn, type TurnLook } from "./lookForTurn";
import {
  getLastOpenConversationId,
  invalidateConversation,
  setLastOpenConversationId,
  useConversation,
  conversationDetailQueryKey,
  conversationsQueryKey,
} from "./useConversations";
import { randomUuid } from "../../util/uuid";

// Before the model list has loaded: never an online model by name.
const DEFAULT_MODEL = AUTO_MODEL_ID;

// The error copy moved to chatErrors.ts (LUM-1015); these stay importable from here.
export { CHAT_DELETED_COPY, STALE_HISTORY_COPY, humaniseChatError } from "./chatErrors";
const CONTINUE_QUESTION = "Continue";
const FAILED_ANSWER_COPY = "This answer could not be completed.";
const STOPPED_COPY = "Stopped";
/** LUM-1191: under a stopped or failed answer whose action was started and never reported back. */
const ACTION_STARTED_COPY = "An action may already have run. Check before you ask again.";

/** Router state a navigation to `/chat` may carry. */
interface ChatLocationState extends Partial<ChatPrefillState> {
  /** "New chat": stay on a new chat instead of reopening the last open one. */
  newChat?: boolean;
  /** "Ask about this document" (LUM-1030): attach this Library document to the new chat. */
  attachDocumentId?: number;
  /** LUM-1040: "New chat in this project" / "Continue in a new chat" from a project chat. */
  projectId?: string;
}

// LUM-1047 fix pass (E2): one line instead of a card, at every width.
function ChatLibraryNote(): JSX.Element {
  return (
    <p
      data-testid="chat-library-note"
      className="m-0 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-center text-xs text-muted-foreground"
    >
      <span>No documents yet.</span>
      <Link to="/documents" className={cn(buttonVariants({ variant: "outline", size: "xs" }), "rounded-full")}>
        Upload a file
      </Link>
      <Link to="/settings/feeds" className={cn(buttonVariants({ variant: "outline", size: "xs" }), "rounded-full")}>
        Add a feed
      </Link>
    </p>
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
  /** LUM-1191: an action was started and never reported back (temporary chat). */
  actionStarted?: boolean;
  /** LUM-1191: still looking whether Core saved the question; no Retry meanwhile. */
  looking?: boolean;
  /** LUM-1013: the model that wrote an answer; null when unknown. */
  model: string | null;
  /** LUM-1014: ids of this message and its versions (saved rows only), and whether they differ. */
  siblings?: string[] | null;
  siblingsDiffer?: boolean;
  /** LUM-1047: the caller's own thumbs on a saved answer. */
  rating: Rating;
  /** LUM-878: where an answer was made (null for a question, or an answer saved before). */
  route: ChatRoute | null;
  /** LUM-1037: names Core found in an answer; linked once the answer is final. */
  entryRefs: EntryRef[];
  /** LUM-1222: the facts an answer used. */
  factRefs?: UsedFact[];
  /** LUM-1143: the reminder card under the answer, while the page remembers it. */
  reminder?: ChatReminderCard;
  /** LUM-1212: something prepared that waits for a press. */
  proposal?: ChatProposal | null;
  /** LUM-1211: the marketplace search this answer still waits for. */
  search?: ActiveSearch | null;
  /** LUM-48: the research run this answer still waits for. */
  research?: ActiveResearch | null;
}

const NOT_SAVED = { kind: "inflight", messageId: null, seq: null, cutOff: false, unsent: false, rating: null } as const;

function savedToDisplay(
  m: ConversationMessage,
  notes: Record<string, string[]>,
  reminders: Record<string, ChatReminderCard>,
): DisplayMessage {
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
    reminder: reminders[m.message_id],
    proposal: m.proposal,
    search: m.role === "assistant" ? m.search : null,
    research: m.role === "assistant" ? m.research : null,
    thinking: m.thinking ?? undefined,
    steps: m.steps ?? [],
    model: m.model,
    siblings: m.siblings ?? null,
    siblingsDiffer: m.siblings_differ === true,
    rating: m.rating ?? null,
    route: m.role === "assistant" ? (m.route ?? null) : null,
    entryRefs: m.role === "assistant" ? (m.entity_refs ?? []) : [],
    factRefs: m.role === "assistant" ? (m.fact_refs ?? []) : [],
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
    route: null,
    entryRefs: [],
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
      reminder: t.reminder,
      proposal: t.proposal,
      thinking: t.thinking,
      steps: t.steps ?? [],
      actionStarted: t.actionStarted,
      looking: t.looking,
      model: t.model ?? null,
      route: t.route ?? null,
      entryRefs: t.entryRefs ?? [],
      factRefs: t.factRefs,
    },
  ];
}

const NO_TURNS: InFlightTurn[] = [];

/** LUM-56: the pending text of a turn sent with web search, until the first chunk arrives. */
const SEARCHING_THE_WEB = "Searching the web…";
// Lines that leave the screen while you type on a phone (tokens.css).
const STEPS_ASIDE = "lumogis-steps-aside flex flex-col gap-2 empty:hidden";
/** The short form of `help.chat.webSearch`, under the "Search the web" row of the + menu. */
const WEB_SEARCH_ROW_DESCRIPTION = "Sends a few words from your message to public search engines.";
/** LUM-48: under the "Deep research" row of the + menu. */
const RESEARCH_ROW_DESCRIPTION = "Reads several web pages and writes a report. Takes a few minutes.";
const RESEARCH_NO_FILES = "Deep research works without files. Remove the file, or switch deep research off.";
/** The labels Core gives a web step that did not run because web search is off for this member. */
const WEB_OFF_LABELS = ["Web search is off", "Web search is off at your privacy level"];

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
  /** LUM-878: "Ask online": this replace goes through Auto's online model. */
  routeHint?: "cloud";
  /** LUM-1127: send this approved text instead of the question. Nothing else sends online here. */
  cleaned?: ApprovedText;
  /** Skip the "already streaming" guard (the automatic second try). */
  force?: boolean;
  /** LUM-56: send `web_search: true`. Callers decide (a tapped suggestion never does). */
  webSearch?: boolean;
  /** LUM-1211: send `stay_home: true` ("Answer at home"). */
  stayHome?: boolean;
  /** LUM-48: send `research: true`; web search is left out then. */
  research?: boolean;
  /** LUM-1017: the files and photos on this question (ready, or the original message's on a resend). */
  attachments?: MessageAttachment[];
  /**
   * LUM-1042: this send is a spoken question. `sendTurn` reports its end to the sink exactly
   * once (default: an error), streams its deltas, and links the sink's signal to its own
   * request. A voice send never passes `replace` or `userMessageId`, so the 409 wait-and-retry
   * and the unsent-turn retry (which call `sendTurn` again) can never re-enter with this sink.
   */
  voice?: VoiceTurnSink;
}

/** LUM-1127: the open panel "Check before it goes online". It belongs to one chat. */
interface OnlinePanel {
  key: string;
  chatKey: string;
  /** What Core is asked to prepare; `null` for the first question of a continued chat. */
  ask: CleanedAsk | null;
  question: string;
  attachments?: MessageAttachment[];
  /** The saved question that is asked again; `null` for a typed one. */
  replaces: string | null;
  /** That question has an answer from home already, so "Answer at home" is not offered. */
  answeredAtHome?: boolean;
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
  const { models, defaultModelId, autoCanGoOnline, autoOnlineOnly, cleanedModelIds, modelError, refreshModels } =
    useModelCatalog(client);
  // LUM-1127: the picker also offers the online models that may be asked with names hidden.
  const pickable = useMemo(() => withCleanedModels(models, cleanedModelIds), [models, cleanedModelIds]);
  const canAskCleaned = pickable.some((m) => m.cleaned === true);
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
  // LUM-56: "Search the web" is on for a chat until it is turned off. Page memory only: another
  // chat, a new chat or a reload starts with it off.
  const [webSearchByChat, setWebSearchByChat] = useState<Record<string, boolean>>({});
  // LUM-48: "Deep research" marks the next question of a chat. Page memory only.
  const [researchByChat, setResearchByChat] = useState<Record<string, boolean>>({});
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
  // LUM-1040: the project a NEW chat starts in. Read once per navigation (`location.key`) from
  // the router state, because the prefill and attach effects below replace that state; they
  // carry `projectId` over. Sent with the first turn while the chat has no id, never after.
  const [newChatProjectId, setNewChatProjectId] = useState<string | null>(null);
  const projectKeyRead = useRef<string | null>(null);
  // "From your Library" in the Add sheet (LUM-1040).
  const [libraryPickerOpen, setLibraryPickerOpen] = useState(false);
  // LUM-1049: the chat list's search words (`null` = closed); page state, so widening or
  // narrowing the window keeps them.
  const [chatSearch, setChatSearch] = useState<string | null>(null);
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
  // The row shows only when Core says this member can search; a temporary chat never searches.
  const webAvailable = shell?.web_search_available === true && !temporary;
  const webOn = webAvailable && webSearchByChat[chatKey] === true;
  const setWebSearch = useCallback((chatId: string, on: boolean) => {
    setWebSearchByChat((prev) => (prev[chatId] === on || (!on && prev[chatId] === undefined) ? prev : { ...prev, [chatId]: on }));
  }, []);
  // A level change or a turned-off service reaches an open page through the shell refetch.
  const webUnavailable = shell !== undefined && !shell.web_search_available;
  useEffect(() => {
    if (webUnavailable) setWebSearchByChat((prev) => (Object.keys(prev).length === 0 ? prev : {}));
  }, [webUnavailable]);

  const researchAvailable = shell?.research_available === true && !temporary;
  const researchOn = researchAvailable && researchByChat[chatKey] === true;
  const setResearch = useCallback((chatId: string, on: boolean) => {
    setResearchByChat((prev) => (prev[chatId] === on || (!on && prev[chatId] === undefined) ? prev : { ...prev, [chatId]: on }));
  }, []);
  const researchUnavailable = shell !== undefined && !shell.research_available;
  useEffect(() => {
    if (researchUnavailable) setResearchByChat((prev) => (Object.keys(prev).length === 0 ? prev : {}));
  }, [researchUnavailable]);

  // --- files and photos (LUM-1017) ------------------------------------------------
  const limits = useIngestLimits(client);
  const chatAttachments = useChatAttachments(client, limits, conversationId ?? null);
  const attachmentChips = chatAttachments.chips;
  const {
    add: addFiles,
    clearAfterSend: clearChipsForSend,
    restore: restoreChipsToComposer,
    release: releaseChips,
    markReading: recheckChips,
    adopt: adoptChips,
    orphan: orphanChips,
    discard: discardChips,
  } = chatAttachments;
  // LUM-1191: a new chat that is saved gets its address without changing `chatKey`; the files
  // that waited in the new chat go with it.
  const addressRef = useRef({ chatKey, conversationId });
  useLayoutEffect(() => {
    const before = addressRef.current;
    addressRef.current = { chatKey, conversationId };
    if (before.conversationId === undefined && conversationId !== undefined && before.chatKey === chatKey) {
      adoptChips(conversationId);
    }
  }, [adoptChips, chatKey, conversationId]);
  // Send pressed while a file is still being read: the message waits, and goes by itself.
  // The wait belongs to the chat it was pressed in. `waiting` is derived in render, so no effect can
  // send into another chat in the commit that switches chats (browser Back and Forward included).
  const [waitingIn, setWaitingIn] = useState<string | null>(null);
  const waiting = waitingIn === chatKey;
  // Leaving the chat ends the wait, so coming back does not send by itself either.
  if (waitingIn !== null && !waiting) setWaitingIn(null);
  const [waitingSlow, setWaitingSlow] = useState(false);
  // Send pressed with a failed chip: say which, for as long as it is still there.
  const [blockAttempted, setBlockAttempted] = useState(false);
  const notReadyBounces = useRef(0);
  // What to tell the reader under an answer about its files, by the answer's id. Core does not
  // save it, so it is kept here for the life of the page, across the move to the saved copy.
  const [answerNotesById, setAnswerNotesById] = useState<Record<string, string[]>>({});
  // LUM-1143: the same for the reminder card of an answer; after a reload only its text is left.
  const [reminderById, setReminderById] = useState<Record<string, ChatReminderCard>>({});
  const pendingNames = attachmentChips.filter((c) => c.phase === "uploading" || c.phase === "reading").map((c) => c.name);
  const failedNames = attachmentChips.filter((c) => c.phase === "failed").map((c) => c.name);

  // The turns this page is sending, for one chat; ignored once another chat is open.
  const [turnState, setTurnState] = useState<{ chatId: string; items: InFlightTurn[] }>({
    chatId: chatKey,
    items: NO_TURNS,
  });
  const pageTurns = turnState.chatId === chatKey ? turnState.items : NO_TURNS;
  // LUM-1191: a turn stopped before Core named it takes its ids from the saved chat.
  const turns = useMemo(() => withSavedIds(pageTurns, detail), [pageTurns, detail]);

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
    const settled = new Set(neverSaved(turns, detail));
    // LUM-1191: in order, so the turns never change places: one whose answer Core still writes
    // holds back the later ones.
    let held = false;
    for (const t of turns) {
      if (t.assistantMessageId === null) continue;
      const done =
        t.state !== "streaming" &&
        detail.messages.some((m) => m.message_id === t.assistantMessageId && isFinalStatus(m.status));
      if (done && !held) settled.add(t.userMessageId);
      else held = true;
    }
    // LUM-1191: a "not sent" question Core saved after all shows as its saved rows, and must not
    // wait in the draft or the box to be asked twice.
    const arrived = savedAfterAll(turns, detail);
    for (const id of arrived) {
      settled.add(id);
      // It arrived: the same words typed again are a new question.
      if (maybeSavedRef.current.get(chatKey)?.userMessageId === id) maybeSavedRef.current.delete(chatKey);
      const question = turns.find((t) => t.userMessageId === id)!.question;
      const key = makeChatDraftKey(chatKey);
      if (inputMirrorRef.current === question) {
        if (draftTimerRef.current !== null) clearTimeout(draftTimerRef.current);
        draftTimerRef.current = null;
        inputMirrorRef.current = "";
        setInput("");
        void deleteDraft(key);
      } else {
        const stored = question.slice(0, DRAFT_MAX_CHARS);
        void getDraft(key).then((d) => (d === stored ? deleteDraft(key) : undefined));
      }
    }
    if (settled.size === 0) return;
    setTurnState((prev) =>
      prev.chatId !== chatKey ? prev : { chatId: chatKey, items: prev.items.filter((t) => !settled.has(t.userMessageId)) },
    );
  }, [detail, turns, chatKey]);

  // --- the model ------------------------------------------------------------
  const model = modelByChat[chatKey] ?? detail?.model ?? initialModel;
  // LUM-1127: a question to such a model goes through the panel. Whatever does not (a spoken or
  // edited question, a suggestion, Continue) is asked at home with Auto, never sent as it is.
  const cleanedPicked = pickable.find((m) => m.id === model)?.cleaned === true;
  const directModel = cleanedPicked ? AUTO_MODEL_ID : model;
  const pickedHere = modelByChat[chatKey] === model;
  const setModel = useCallback((chatId: string, id: string) => {
    setModelByChat((prev) => (prev[chatId] === id ? prev : { ...prev, [chatId]: id }));
  }, []);

  // Move the chat off a model that is listed but off (no API key, not turned on,
  // privacy mode) or gone. The picker disables off models, so this never overrides a
  // choice the user could have made. A chat on Auto stays there, and nothing here picks
  // an online model: a saved chat (also after another pick), and a new chat that carried another chat's model over,
  // only move to a model on this computer or to Auto.
  const carriedHere = carried?.id === chatKey;
  useEffect(() => {
    if (models.length === 0) return;
    const current = models.find((m) => m.id === model);
    if (current?.enabled || (cleanedPicked && pickedHere) || (current && isAutoModel(current))) return;
    const saved = conversationId !== undefined;
    let next: string | undefined;
    if (saved) next = pickAfterMissingModel(models, defaultModelId, autoOnlineOnly);
    // A new chat on Auto is safe also when Auto answers online: Core holds private pieces back.
    else if (carriedHere) next = pickAfterMissingModel(models, defaultModelId) ?? pickStartModel(models, null);
    // Nothing usable and the current model is listed: stay (the picker says why).
    else if (!current || models.some((m) => m.enabled)) next = pickStartModel(models, defaultModelId);
    if (next && next !== model) setModel(chatKey, next);
  }, [autoOnlineOnly, carriedHere, chatKey, cleanedPicked, conversationId, defaultModelId, model, models, pickedHere, setModel]);
  // LUM-1127 without a model on this computer: what skips the panel (spoken, edited, a
  // suggestion, Continue) would go online through Auto as it is, so it is told to stay home.
  const hasLocalModel = models.some((m) => m.is_local && m.enabled && !isAutoModel(m) && !m.retired);
  const keepHome = cleanedPicked && !hasLocalModel;

  // --- temporary chat (LUM-1014) ---------------------------------------------------
  // Always called (hooks cannot be conditional); it does nothing until `send`.
  const tmp = useTemporaryChat({
    client,
    model: directModel,
    keepHome,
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
  // LUM-1191: the draft for words whose chat was never saved, or is gone. One per member. A ref,
  // so the draft effect below does not run again when the member arrives.
  const nextNewChatDraftRef = useRef("");
  nextNewChatDraftRef.current = makeChatDraftKey(`next-new-chat:${signedIn?.id}`);
  /** Mirrors composer text for IndexedDB flush on chat switches / unload. */
  const inputMirrorRef = useRef("");
  const draftTimerRef = useRef<number | null>(null);
  const prevChatKeyRef = useRef<string | null>(null);
  const submissionBackupRef = useRef("");
  const lastChatKeyRef = useRef<string | null>(null);
  const wowDismissOnSendRef = useRef(false);
  const suppressDraftHydrateRef = useRef(false);
  // LUM-1191: words of typed sends Core has not named yet, for a page that closes meanwhile.
  const unnamedSendsRef = useRef(new Set<(openChat: string | null) => void>());
  // LUM-1191: by chat, a typed send whose words went back although Core may still save it. The
  // same words and files sent again use its id, so it cannot be saved twice.
  // NOTE: words of a new chat that move to the next new chat get a new chat id, so a new id too.
  const maybeSavedRef = useRef(new Map<string, { userMessageId: string; question: string; files: string }>());
  // LUM-1191: the open chat is a new one, not saved yet.
  const openUnsavedRef = useRef(false);
  openUnsavedRef.current = conversationId === undefined;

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
    void navigate(location.pathname, {
      replace: true,
      state: { newChat: true, ...(state.projectId ? { projectId: state.projectId } : {}) },
    });
  }, [applyComposerPrefill, location.pathname, location.state, navigate]);

  // "Ask about this document" (LUM-1030): a new chat with the document attached and ready in
  // the composer. It never sends. The key ref keeps StrictMode's second effect run from posting
  // the document twice.
  const consumedAttachKeyRef = useRef<string | null>(null);
  const { addLibrary: attachLibraryDocumentChip } = chatAttachments;
  useEffect(() => {
    const state = location.state as ChatLocationState | null;
    if (state === null || state === undefined || typeof state.attachDocumentId !== "number") return;
    if (consumedAttachKeyRef.current === location.key) return;
    consumedAttachKeyRef.current = location.key;
    attachLibraryDocumentChip(state.attachDocumentId);
    void navigate(location.pathname, {
      replace: true,
      state: { newChat: true, ...(state.projectId ? { projectId: state.projectId } : {}) },
    });
  }, [attachLibraryDocumentChip, location.key, location.pathname, location.state, navigate]);

  // LUM-1040: a chat that has an id belongs to its stored project; only a new chat carries one.
  useEffect(() => {
    if (conversationId !== undefined || temporary) {
      setNewChatProjectId(null);
      // Back to the same history entry later must read its router state again.
      projectKeyRead.current = null;
      return;
    }
    if (projectKeyRead.current === location.key) return;
    projectKeyRead.current = location.key;
    const state = location.state as ChatLocationState | null;
    setNewChatProjectId(typeof state?.projectId === "string" ? state.projectId : null);
  }, [conversationId, location.key, location.state, temporary]);

  useEffect(() => {
    lastChatKeyRef.current = chatKey;
  }, [chatKey]);

  const cancelStream = useCallback((): void => {
    abortRef.current?.abort();
    abortRef.current = null;
    // Stop, and leaving the chat, also end a send that is waiting for a file (LUM-1017).
    setWaitingIn(null);
  }, []);

  // LUM-1191: streams ended by leaving the chat, not by Stop. A browser hears the abort before
  // React has shown the other chat, so the open chat does not tell them apart.
  const leftStreamsRef = useRef(new WeakSet<AbortController>());
  const leaveStream = useCallback((): void => {
    if (abortRef.current !== null) leftStreamsRef.current.add(abortRef.current);
    cancelStream();
  }, [cancelStream]);

  // LUM-1042 — "Talk": voice mode. The loop's sends go through the page's one `sendTurn` (via
  // `sendTurnRef`, once the page is idle); Stop is the page's own `cancelStream`.
  const voiceCloseRef = useRef<() => void>(() => undefined);
  const { voiceSend } = useVoiceSend({
    streaming,
    sendTurnRef: sendTurnRef as Parameters<typeof useVoiceSend>[0]["sendTurnRef"],
    conversationId,
    webOn,
    chatKey,
    refetchDetail: () => detailQ.refetch(),
    closeVoice: () => voiceCloseRef.current(),
  });
  const voice = useVoiceMode({
    client,
    send: voiceSend,
    stopAnswer: cancelStream,
    homeVoice: shell?.home_voice_available === true,
  });
  voiceCloseRef.current = voice.close;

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
  // LUM-1049: `/chat?search=<words>` ("Show all in chats") opens the chat list's search on those
  // words and then leaves the URL. One `navigate` per location: every branch that navigates
  // drops `search` from its target, and a location that goes nowhere is replaced without it.
  useEffect(() => {
    if (temporary) return; // /chat/temporary has no id, and must not jump to the last saved chat
    if (conversationId !== undefined) return;
    const params = new URLSearchParams(location.search);
    const search = params.get("search");
    if (search !== null) {
      setChatSearch(search);
      if (!chatsInSidebar) setChatsOpen(true);
      params.delete("search");
    }
    const session = params.get("session");
    if (session !== null && session.length > 0) {
      void navigate(`/chat/${encodeURIComponent(session)}`, { replace: true });
      return;
    }
    const stay = (): void => {
      if (search === null) return;
      const rest = params.toString();
      void navigate(
        { pathname: location.pathname, search: rest ? `?${rest}` : "" },
        { replace: true, state: location.state },
      );
    };
    const state = location.state as ChatLocationState | null;
    if (state?.newChat === true || typeof state?.prefill === "string") {
      stay();
      return;
    }
    const last = getLastOpenConversationId();
    if (last !== null) {
      void navigate(`/chat/${encodeURIComponent(last)}`, { replace: true });
      return;
    }
    stay();
  }, [chatsInSidebar, conversationId, location.pathname, location.search, location.state, navigate, temporary]);

  /** The chat is gone (deleted here or elsewhere): close it and say so. */
  const closeDeletedChat = useCallback(
    (id: string | undefined) => {
      if (id !== undefined && getLastOpenConversationId() === id) setLastOpenConversationId(null);
      // Its waiting files go to the new chat (LUM-1191).
      if (id !== undefined) orphanChips(id);
      leaveStream();
      // A new chat gets a new id: the old one is gone for good (Core answers 404 to it).
      setPendingId(randomUuid());
      void navigate("/chat", { replace: true, state: { newChat: true } });
      setSubmitError(CHAT_DELETED_COPY);
      void invalidateConversation(queryClient, null);
    },
    [leaveStream, navigate, orphanChips, queryClient],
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
    (opts?: { seed?: ChatMessageDTO[]; skipSummarise?: boolean; projectId?: string | null }) => {
      leaveStream();
      if (opts?.skipSummarise !== true) summariseLeft();
      setSubmitError(null);
      setSeed(opts?.seed ? { chatId: null, messages: opts.seed, at: Date.now() } : null);
      const nextId = randomUuid();
      setModelByChat((prev) => ({ ...prev, [nextId]: model }));
      setCarried({ id: nextId, model });
      setPendingId(nextId);
      void navigate("/chat", {
        state: { newChat: true, ...(opts?.projectId ? { projectId: opts.projectId } : {}) },
      });
    },
    [leaveStream, model, navigate, summariseLeft],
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
    leaveStream();
    summariseLeft();
    void navigate("/chat/temporary");
  }, [leaveStream, confirmLeaveTemporary, navigate, summariseLeft, temporary, tmp, tmpTurns.length]);

  const handleOpenChat = useCallback(
    async (id: string, href?: string): Promise<void> => {
      if (id === conversationId) {
        // The chat is open already (a search result in it): only move to the message (LUM-1049).
        if (href !== undefined && href.includes("?m=")) void navigate(href);
        return;
      }
      if (temporary && tmpTurns.length > 0 && !(await confirmLeaveTemporary())) return;
      leaveStream();
      summariseLeft();
      setSeed(null);
      setSubmitError(null);
      void navigate(href ?? `/chat/${encodeURIComponent(id)}`);
    },
    [leaveStream, confirmLeaveTemporary, conversationId, navigate, summariseLeft, temporary, tmpTurns.length],
  );

  const handleDeleted = useCallback(
    (id: string) => {
      if (getLastOpenConversationId() === id) setLastOpenConversationId(null);
      // LUM-1191: files of a chat that is not open are removed; in the open one they could be sent.
      if (id !== conversationId) {
        discardChips(id);
        return;
      }
      orphanChips(id);
      leaveStream();
      setSeed(null);
      void navigate("/chat", { state: { newChat: true } });
    },
    [leaveStream, conversationId, discardChips, navigate, orphanChips],
  );

  // A household-shared chat is read-only: "Continue in a new chat" carries its seed into a new one.
  const [continueError, setContinueError] = useState<string | null>(null);
  const handleContinueInNewChat = useCallback(async () => {
    if (conversationId === undefined) return;
    setContinueError(null);
    try {
      const res = await continueConversation(client, conversationId);
      // LUM-1040: a chat in a project continues in the same project, so its text never moves
      // into an ordinary chat.
      startNewChat({
        seed: res.seed_messages,
        skipSummarise: true,
        projectId: detailQ.data?.project_id ?? null,
      });
    } catch {
      setContinueError("Could not start a new chat from this one. Try again.");
    }
  }, [client, conversationId, detailQ.data?.project_id, startNewChat]);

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
      let d = await getDraft(makeChatDraftKey(currentId));
      // LUM-1191: words refused after their chat was left wait for the next new chat.
      let waited = false;
      if (!d && openUnsavedRef.current) {
        d = await getDraft(nextNewChatDraftRef.current);
        waited = Boolean(d);
      }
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
      if (d && waited) {
        // Only now that they are in the box.
        void setDraft(makeChatDraftKey(currentId), d);
        void deleteDraft(nextNewChatDraftRef.current);
      }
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

  // LUM-1191: a closed page has no open chat, so a late answer puts nothing on it and does not
  // navigate. Declared after the effect above, so the draft is stored first. StrictMode's second
  // mount sets the key again.
  useEffect(() => {
    const unnamed = unnamedSendsRef.current;
    return () => {
      const openChat = lastChatKeyRef.current;
      lastChatKeyRef.current = null;
      // Written now, not after the look: a sign-out wipes drafts right after this.
      for (const keep of unnamed) keep(openChat);
      unnamed.clear();
    };
  }, []);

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
          route: null,
          entryRefs: [],
          ...NOT_SAVED,
        }),
      );
    }
    for (const m of savedRows) out.push(savedToDisplay(m, answerNotesById, reminderById));
    for (const t of turns) out.push(...turnToDisplay(t, answerNotesById));
    return out;
  }, [activeSeed, answerNotesById, detail, reminderById, savedRows, temporary, tmpTurns, turns]);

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
      // Core's own answer (reminders, shared lists): there is no such model to ask.
      last.model === ANSWERED_BY_CORE ||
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
      if (opts.voice?.signal.aborted) {
        opts.voice.onEnd("stopped"); // interrupted before it was sent
        return;
      }
      if (!online || (streaming && opts.force !== true) || !canSend) {
        // The loop must hear why nothing happened, or voice mode waits in "Thinking…".
        opts.voice?.onEnd("error", !online ? VOICE_OFFLINE : streaming ? VOICE_BUSY : VOICE_CANNOT_SEND);
        return;
      }
      const { question, replace, fromComposer = false, isEdit = false } = opts;
      const attached = opts.attachments ?? [];
      const replacing = replace !== undefined;
      const chatId = chatKey;
      const sentAs = client.getSessionUserId();
      const wasNewChat = conversationId === undefined;
      const draftKey = makeChatDraftKey(chatId);
      // LUM-1191: once another chat is open, nothing of this send goes onto the page.
      const here = (): boolean => lastChatKeyRef.current === chatId;
      const showError = (copy: string): void => {
        if (here()) setSubmitError(copy);
      };
      // What goes back into the box if the send fails. Kept here: a send from another chat
      // overwrites the backup while this one is still waiting.
      const words = fromComposer ? input : submissionBackupRef.current;
      if (fromComposer) {
        submissionBackupRef.current = input;
        if (draftTimerRef.current !== null) {
          clearTimeout(draftTimerRef.current);
          draftTimerRef.current = null;
        }
        // LUM-1191: the whole words, so no older draft stays and the clean-up below finds them.
        void setDraft(draftKey, input);
      }
      const composerHadFocus = fromComposer && document.activeElement === composerRef.current;

      let keepDraft = false;
      let restored = false;
      // LUM-1017: the chips of a message sent from the composer, held until Core saves the turn.
      let heldChips: AttachmentChip[] | null = null;
      // LUM-1191: a late refusal never overwrites newer words, in the box or in a draft. A question
      // that shows nowhere else goes above them.
      const boxFree = (): boolean => inputMirrorRef.current.trim() === "";
      const fillBox = (text: string): void => {
        // A draft write still waiting would put the older text back.
        if (draftTimerRef.current !== null) clearTimeout(draftTimerRef.current);
        draftTimerRef.current = null;
        setInput(text);
        inputMirrorRef.current = text;
        // Words put back are not sent by themselves with a message that waits for a file.
        if (text !== "") setWaitingIn(null);
      };
      const above = (text: string, newer: string): string =>
        newer.trim() === "" || newer === text ? text : `${text}\n\n${newer}`;
      const putInDraft = async (key: string, text: string): Promise<void> => {
        await setDraft(key, above(text, (await getDraft(key)) ?? ""));
      };
      /** The words stay in this chat's draft. On the open chat the box says what is newer. */
      const keepInDraft = (text: string): void => {
        keepDraft = true;
        // Signed out meanwhile: write nothing.
        if (client.getSessionUserId() !== sentAs) return;
        // A closed page stored the typed words then: don't write them twice.
        if (fromComposer && lastChatKeyRef.current === null) return;
        if (!here()) void putInDraft(draftKey, text);
        else if (boxFree()) void setDraft(draftKey, text);
      };
      /** The chat was left: the words wait in its draft, or for the next new chat. */
      const keepWords = (text: string, gone: boolean): void => {
        if (lastChatKeyRef.current === null) {
          keepDraft = true; // as in keepInDraft
          return;
        }
        if (!gone && savedChatId() !== null) {
          keepInDraft(text);
        } else if (lastChatKeyRef.current !== null && openUnsavedRef.current && boxFree()) {
          // A new chat with an empty box is open: the files show there too.
          fillBox(text);
        } else {
          void putInDraft(nextNewChatDraftRef.current, text);
        }
      };
      /** False when newer words were in the box too, or the chat was left. */
      const restoreComposer = (gone = false): boolean => {
        if (here()) {
          const alone = boxFree();
          // A send that did not come from the box has no words of its own to add.
          if (!alone && !fromComposer) return false;
          const text = above(words, inputMirrorRef.current);
          restored = true;
          fillBox(text);
          void setDraft(draftKey, text);
          return alone;
        }
        if (fromComposer) keepWords(words, gone);
        return false;
      };
      /** The turn was not saved: its files go back to the composer next to the text. */
      const restoreChips = (gone = false): void => {
        // A chat that was never saved, or is gone, has no place for them but the new chat.
        if (heldChips !== null) {
          const to = gone ? null : (conversationId ?? null);
          restoreChipsToComposer(heldChips, to);
          // Nor are files put back into the open chat.
          if (to === (openUnsavedRef.current ? null : lastChatKeyRef.current)) setWaitingIn(null);
        }
        heldChips = null;
      };
      const releaseHeldChips = (): void => {
        if (heldChips !== null) releaseChips(heldChips);
        heldChips = null;
      };

      const files = attached.map((a) => a.attachment_id).join();
      const maybe = maybeSavedRef.current.get(chatId);
      const again = fromComposer && maybe?.question === question && maybe.files === files;
      const userMessageId = opts.userMessageId ?? (again ? maybe.userMessageId : randomUuid());
      const created = Date.now();
      const baseDetail = replace?.detail ?? opts.freshDetail ?? detail;
      // An approved text and "Ask online" are the member's own choice to go online. Research
      // never starts on a turn that stays home, so it is left alone.
      const stayHome =
        opts.stayHome === true ||
        (keepHome && opts.cleaned === undefined && opts.routeHint === undefined && opts.research !== true);
      const body = buildChatTurnBody({
        // LUM-878: "Ask online" is an Auto request; the picker stays as it is.
        model: opts.cleaned ? opts.cleaned.model : opts.routeHint ? AUTO_MODEL_ID : directModel,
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
        routeHint: opts.routeHint ?? null,
        // LUM-1040: while the chat has no id (a first turn that failed and is retried still
        // carries it), never after.
        projectId: wasNewChat ? newChatProjectId : null,
        webSearch: opts.webSearch === true,
        research: opts.research === true,
        voice: opts.voice !== undefined,
        stayHome,
      });
      // A "not sent" turn goes. A stopped turn without Core's ids stays on the page (LUM-1191):
      // the saved chat gives it its ids, or shows that Core never had it. It is not sent again.
      // A replace starts from the saved rows just fetched, so no earlier turn stays.
      setTurnState((prev) => ({
        chatId,
        items: replacing
          ? []
          : (prev.chatId === chatId ? prev.items : []).filter(
              (t) => t.userMessageId !== userMessageId && (t.assistantMessageId !== null || t.state === "aborted"),
            ),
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
        ...(opts.webSearch === true ? { webSearch: true } : {}),
        ...(stayHome ? { stayHome: true } : {}),
        ...(opts.research === true ? { research: true } : {}),
      });
      if (fromComposer) {
        fillBox("");
        noteFirstSend();
      }
      if (fromComposer && attached.length > 0) heldChips = clearChipsForSend();
      setSubmitError(null);
      setAnnouncement("");
      setStreaming(true);
      setStreamStatus(opts.webSearch === true ? SEARCHING_THE_WEB : null);
      stick.attach();

      const controller = new AbortController();
      abortRef.current = controller;
      // LUM-1042: the sink's signal is NOT linked to this controller. An interrupt calls Stop
      // (`cancelStream`, which aborts `abortRef`); closing voice mode must not stop an answer
      // that is already being written (End stops audio, not the answer). The signal is read at
      // the entry of this function and by `voiceSend`, for a send that has not gone out yet.
      // How this send ends for the voice loop. It DEFAULTS TO ERROR, so every exit that does not
      // set it (any non-OK HTTP branch, `failBeforeSave`) still ends the voice turn instead of
      // leaving voice mode in "Thinking…". A new outcome branch that should be heard as
      // something else must set it.
      let voiceOutcome: { kind: "complete" | "stopped" | "error"; copy?: string; code?: string } = {
        kind: "error",
        copy: VOICE_SEND_FAILED_COPY,
      };
      const watchdog = createStreamWatchdog({
        onQuiet: () => setStreamStatus((cur) => cur ?? STILL_WORKING_COPY),
        onIdle: () => controller.abort(new ChatIdleTimeout()),
      });
      const idled = (): boolean => controller.signal.reason instanceof ChatIdleTimeout;
      const left = (): boolean => leftStreamsRef.current.has(controller) || !here();
      let gotIds = false;
      let retryReplace: SendOptions | null = null;
      /** The chat has an id Core knows once the first chunk arrived. */
      const savedChatId = (): string | null => (wasNewChat ? (gotIds ? chatId : null) : chatId);

      // LUM-1191: the draft a closing page stored for this send, if it did.
      let storedOnClose: { key: string; text: string } | null = null;
      const keepOnClose = (openChat: string | null): void => {
        const saved = savedChatId();
        // A new chat cannot be reached again, so its words wait for the next new chat.
        storedOnClose =
          saved !== null
            ? { key: draftKey, text: words }
            : {
                key: nextNewChatDraftRef.current,
                text: above(words, openChat === chatId ? inputMirrorRef.current : ""),
              };
        void prependDraft(storedOnClose.key, storedOnClose.text);
      };
      if (fromComposer) unnamedSendsRef.current.add(keepOnClose);
      let looking = false;

      const remember = (): void => {
        if (fromComposer) maybeSavedRef.current.set(chatId, { userMessageId, question, files });
      };

      /** Core has the question: the words are not kept anywhere. */
      const forgetWords = async (): Promise<void> => {
        if (maybeSavedRef.current.get(chatId)?.userMessageId === userMessageId) maybeSavedRef.current.delete(chatId);
        const stored = storedOnClose ?? { key: draftKey, text: words };
        const text = stored.text.slice(0, DRAFT_MAX_CHARS); // as the draft holds it
        const draft = await getDraft(stored.key);
        if (draft === text) await deleteDraft(stored.key);
        // A closing page put the words above an older draft.
        else if (storedOnClose !== null && draft?.startsWith(`${text}\n\n`)) {
          await setDraft(stored.key, draft.slice(text.length + 2));
        }
      };
      /**
       * LUM-1191: no first chunk came, so look whether Core saved the question. Not waited for.
       * `notSaved` puts words and files back; `gone` when the saved chat is no longer there.
       */
      const lookThen = (
        notSaved: (seen: TurnLook, gone: boolean) => void,
        saved?: () => void,
        onItsWay = true,
      ): void => {
        const chips = heldChips;
        heldChips = null;
        keepDraft = true;
        looking = true;
        void lookForTurn(client, chatId, userMessageId, onItsWay).then(async (seen) => {
          unnamedSendsRef.current.delete(keepOnClose);
          // Signed out: nothing more is written.
          if (seen === "signed-out") return;
          if (seen === "saved") {
            if (chips !== null) releaseChips(chips);
            await forgetWords();
            saved?.();
            return;
          }
          // The page closed: the words were stored then, and nothing more is written.
          if (lastChatKeyRef.current === null) return;
          heldChips = chips;
          remember(); // Core may still save it after the looks
          notSaved(seen, seen === "gone" && !wasNewChat);
        });
      };
      /** The chat was left before Core named a typed question. */
      const lookAfterLeaving = (): void => {
        // Back in the chat meanwhile: no Retry, or the question could be sent and put back.
        patchTurn(chatId, userMessageId, { looking: true });
        lookThen(
          (_, gone) => {
            dropTurn(chatId, userMessageId);
            restoreComposer(gone);
            restoreChips(gone);
          },
          () => patchTurn(chatId, userMessageId, { looking: false }),
        );
      };
      /** Core saved the turn after all: show the saved chat. */
      const showSaved = (): void => {
        dropTurn(chatId, userMessageId);
        if (here()) {
          setSubmitError(null);
          if (wasNewChat) void navigate(`/chat/${encodeURIComponent(chatId)}`, { replace: true });
        }
        void invalidateConversation(queryClient, chatId);
      };

      /** The send failed before Core named the turn's ids. `status` is null when no answer came. */
      const failBeforeSave = async (copy: string, status: number | null, code: string | null): Promise<void> => {
        const outcome = classifySendFailure({ replacing, gotIds: false, status, error: code });
        // The question stays in the composer (and its draft) only when it came from there.
        copy = chatFailureCopy(copy, chatDownloadingRef.current, fromComposer);
        showError(copy);
        if (opts.voice !== undefined) {
          // A spoken question Core never saved: the sheet already shows the error and the member
          // asks again by speaking, so no Retry bubble is left that could later send it as typed.
          voiceOutcome = { kind: "error", copy, code: voiceCode ?? undefined };
          dropTurn(chatId, userMessageId);
          return;
        }
        if (outcome === "drop-and-refetch" && replace) {
          // `committed`: Core deleted the target and saved the new question; `unknown`: no reading.
          // Once the chat was left, `detailQ` is the open chat's: there is nothing to look at.
          let state: "rolled-back" | "committed" | "unknown" = here() ? "rolled-back" : "unknown";
          if (here() && (status === null || status >= 500)) {
            // No answer, or a server error that may come after `begin_turn` committed the
            // delete (VERIFY-PLAN LUM-1015): Core may or may not have committed. Look.
            const res = await detailQ.refetch();
            if (!here() || res.isError || !res.data) state = "unknown";
            else if (res.data.messages.some((m) => m.message_id === replace.target.messageId)) state = "rolled-back";
            else state = "committed";
          }
          dropTurn(chatId, userMessageId);
          if (isEdit) {
            if (state === "rolled-back") setEditing({ messageId: replace.target.messageId, text: question });
            else {
              // Keep the words, but never in a way that sends the question twice: the composer is
              // refilled only when the saved chat does not already hold the new question.
              keepInDraft(question);
              const saved =
                state === "committed" &&
                (await detailQ.refetch()).data?.messages.some((m) => m.message_id === userMessageId);
              if (here() && (state === "unknown" || saved !== true)) fillBox(above(question, inputMirrorRef.current));
            }
          }
          return;
        }
        if (heldChips !== null && (status === null || status >= 500)) {
          // LUM-1191: Core may have saved it. Refilled then, the next Send would be refused.
          lookThen((_, gone) => {
            dropTurn(chatId, userMessageId);
            restoreComposer(gone);
            restoreChips(gone);
          // Core's own 500 or 503 ends the request; no answer, or a proxy's, may not have.
          }, showSaved, status === null || status === 502 || status === 504);
          return;
        }
        if (heldChips !== null || (opts.cleaned !== undefined && fromComposer)) {
          // LUM-1127: the same for an approved question, whose Retry would ask at home.
          // LUM-1017: a question with files goes back to the composer, text and chips together,
          // instead of waiting in the transcript: one more Send is the retry.
          dropTurn(chatId, userMessageId);
          if (status === null || status >= 500) remember();
          restoreComposer();
          restoreChips();
          return;
        }
        // A new question Core never saved: keep it on screen with Retry; the text stays in the draft.
        patchTurn(chatId, userMessageId, { state: "unsent", errorDetail: copy });
        if (fromComposer) {
          // These words come back from the draft, and Core may still save the question.
          if (status === null || status >= 500) remember();
          // A new chat that was left cannot be reached again, nor can its draft.
          if (!here() && savedChatId() === null) keepWords(question, false);
          else keepInDraft(question);
        }
      };

      let acc = "";
      let savedAnswerId: string | null = null;
      let voiceCode: string | null = null;
      try {
        const res =
          opts.cleaned !== undefined
            ? await sendCleaned(
                client,
                opts.cleaned,
                { user_message_id: userMessageId, after_message_id: body.after_message_id },
                controller.signal,
              )
            : await client.fetch("/api/v1/chat/completions", {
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
            if (maybeSavedRef.current.get(chatId)?.userMessageId === userMessageId) maybeSavedRef.current.delete(chatId);
            dropTurn(chatId, userMessageId);
            // LUM-1191: a new chat sent again: Core has it, so open its address.
            if (wasNewChat && here()) void navigate(`/chat/${encodeURIComponent(chatId)}`, { replace: true });
            return;
          }
          if (res.status === 409 && detailLiteral === "attachment_already_sent" && heldChips !== null) {
            // LUM-1191: Core refuses an id it holds before it looks at the files, so they are on
            // another message: the words stay and those files leave the composer.
            const ids = await attachmentIdsFrom(res);
            const sent: AttachmentChip[] = heldChips.filter(
              (c) => ids.length === 0 || ids.includes(c.attachmentId ?? ""),
            );
            heldChips = heldChips.filter((c) => !sent.includes(c));
            releaseChips(sent);
            dropTurn(chatId, userMessageId);
            restoreComposer();
            restoreChips();
            showError(alreadySentRemoved(sent.length));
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
          if (res.status === 409 && detailLiteral === "stale_history" && (opts.userMessageId !== undefined || again) && here()) {
            // Sent again with the same id: the first request may have committed after we gave up.
            const fresh = (await detailQ.refetch()).data;
            if (fresh?.messages.some((m) => m.message_id === userMessageId)) {
              if (maybeSavedRef.current.get(chatId)?.userMessageId === userMessageId) maybeSavedRef.current.delete(chatId);
              dropTurn(chatId, userMessageId);
              return;
            }
          }
          if (res.status === 409 && (detailLiteral === "attachment_not_ready" || detailLiteral === "attachment_failed")) {
            // Core read a file differently from the page (another tab, a retry): look again. A file
            // still being read puts the message back to waiting; one that failed shows on its chip.
            dropTurn(chatId, userMessageId);
            const back = restoreComposer();
            restoreChips();
            recheckChips(await attachmentIdsFrom(res));
            if (!here()) return;
            if (detailLiteral === "attachment_failed") {
              setBlockAttempted(true);
            } else if (notReadyBounces.current < 3) {
              notReadyBounces.current += 1;
              // Stopped, or the chat was left, while Core answered: no wait, even after coming back.
              // Newer words in the box are not sent by themselves.
              if (!controller.signal.aborted && back) setWaitingIn(chatId);
            } else {
              setSubmitError(humaniseChatError(res.status, detailLiteral));
            }
            return;
          }
          if (res.status === 404 && detailLiteral === "conversation_not_found" && !replacing) {
            dropTurn(chatId, userMessageId);
            // NOTE: this refills the composer with the last TYPED message for every non-replace
            // send, so a tapped suggestion in a chat deleted on another device refills it too
            // (rare, harmless). A spoken question skips it.
            if (opts.voice === undefined) {
              restoreComposer(true);
              restoreChips(true);
            }
            if (here()) {
              // The composer text must survive the move to a new chat (the next chat's draft would replace it).
              suppressDraftHydrateRef.current = true;
              closeDeletedChat(conversationId);
            } else {
              // LUM-1191: another chat is open: stay there.
              if (getLastOpenConversationId() === chatId) setLastOpenConversationId(null);
              orphanChips(chatId);
              void invalidateConversation(queryClient, null);
            }
            return;
          }
          voiceCode = detailLiteral;
          const refused = opts.cleaned !== undefined ? sendRefusedCopy(res.status, detailLiteral) : null;
          await failBeforeSave(refused ?? humaniseChatError(res.status, detailLiteral), res.status, detailLiteral);
          // The level or the feature changed since the list was read.
          if (opts.cleaned !== undefined && (res.status === 403 || res.status === 404)) void refreshModels();
          // A non-OK status (e.g. 503 when Ollama is down) is the strongest live signal a
          // service is unavailable — reconcile the banner now.
          if (res.status !== 409 && res.status !== 404) refreshHealth();
          return;
        }

        let sawDelta = false;
        let streamError: string | null = null;
        let modelError: string | null = null;
        let docSources: SourceItem[] = [];
        let webSources: SourceItem[] = [];
        await consumeChatStream(res.body, {
          onActivity: () => watchdog.activity(),
          onContextCitations: (citations) => {
            docSources = sourceItems(citations);
            patchTurn(chatId, userMessageId, { sources: [...docSources, ...webSources] });
          },
          // LUM-56: only the pages whose text reached the model.
          onWebSources: (list) => {
            webSources = webSourceItems(list);
            patchTurn(chatId, userMessageId, { sources: [...docSources, ...webSources] });
          },
          onConversation: (meta) => {
            gotIds = true;
            unnamedSendsRef.current.delete(keepOnClose);
            maybeSavedRef.current.delete(chatId);
            savedAnswerId = meta.assistant_message_id;
            // LUM-48: the marked question went out, so the mark is off again. A repeat of an
            // older question leaves it.
            if (opts.research === true && (fromComposer || opts.userMessageId !== undefined)) {
              setResearch(chatId, false);
            }
            notReadyBounces.current = 0;
            // Core saved the turn, so the files are on the question for good.
            releaseHeldChips();
            patchTurn(chatId, userMessageId, { assistantMessageId: meta.assistant_message_id });
            // Saving the question brought an archived chat back; the line must not reappear
            // between the end of the answer and the next read.
            const savedKey = conversationDetailQueryKey(meta.conversation_id);
            if (queryClient.getQueryData<ConversationDetail>(savedKey)?.archived === true) {
              queryClient.setQueryData<ConversationDetail>(savedKey, (old) => old && { ...old, archived: false });
              // The lists change now too; not the detail, whose answer is still streaming.
              void invalidateConversation(queryClient, null);
            }
            if (wasNewChat) {
              // The chat exists now: it gets its address and shows in the list.
              void navigate(`/chat/${encodeURIComponent(meta.conversation_id)}`, { replace: true });
              void invalidateConversation(queryClient, null);
              if (opts.cleaned !== undefined && newChatProjectId !== null) {
                // LUM-1127: this way of sending names no project, so the new chat is filed now.
                moveToProject(client, meta.conversation_id, newChatProjectId)
                  .then(() => invalidateConversation(queryClient, meta.conversation_id))
                  .catch((err: unknown) =>
                    notifyError(describeError(err, { action: "put this chat in the project" })),
                  );
              }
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
            // The first chunk is here: the search is done, whatever it found.
            setStreamStatus((cur) => (cur === SEARCHING_THE_WEB ? null : cur));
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
            // Core says web search is off for this member: the toggle was out of date.
            if (step.kind === "web" && step.ran === false && WEB_OFF_LABELS.includes(step.label)) {
              setWebSearch(chatId, false);
            }
          },
          onRoute: (route) => {
            patchTurn(chatId, userMessageId, { route });
          },
          onEntries: (refs) => {
            patchTurn(chatId, userMessageId, { entryRefs: refs });
          },
          onFacts: (facts) => {
            patchTurn(chatId, userMessageId, { factRefs: facts });
          },
          onReminder: (reminder) => {
            patchTurn(chatId, userMessageId, { reminder });
            if (savedAnswerId !== null) {
              const key = savedAnswerId;
              setReminderById((prev) => ({ ...prev, [key]: reminder }));
            }
          },
          // LUM-1212: Core saves the card with the answer, so the saved copy brings it back.
          onProposal: (proposal) => {
            patchTurn(chatId, userMessageId, { proposal });
          },
          onContext: (fit) => {
            setLongChatByChat((prev) => ({
              ...prev,
              [chatId]: worseState(prev[chatId] ?? "none", longChatState(fit)),
            }));
          },
          onDelta: (delta: string) => {
            // A blank piece is not an answer: Core sends one after every tool round (LUM-1188).
            if (delta.trim() !== "") sawDelta = true;
            acc += delta;
            watchdog.token();
            setStreamStatus(null);
            appendToTurn(chatId, userMessageId, delta);
            opts.voice?.onDelta(delta);
          },
          // LUM-1188: the sentence about a failed model is shown where Core saves it, in the
          // answer row, but it is not an answer: voice mode does not read it out as one.
          onModelError: (text: string) => {
            modelError = text;
            watchdog.token();
            setStreamStatus(null);
            appendToTurn(chatId, userMessageId, text);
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
            showError(chatFailureCopy(IDLE_TIMEOUT_COPY, chatDownloadingRef.current, false));
          } else {
            await failBeforeSave(IDLE_TIMEOUT_COPY, null, null);
          }
          setAnnouncement(IDLE_TIMEOUT_COPY);
          refreshHealth();
          voiceOutcome = { kind: "error", copy: IDLE_TIMEOUT_COPY };
          return;
        }

        if (controller.signal.aborted) {
          // Stop: keep the partial answer; Core saves it as "stopped". No refill — the question is saved.
          if (replacing && !gotIds) dropTurn(chatId, userMessageId);
          else patchTurn(chatId, userMessageId, { state: "aborted" });
          setAnnouncement("Answer stopped");
          voiceOutcome = { kind: "stopped" };
          if (!gotIds && fromComposer && left()) lookAfterLeaving();
          return;
        }

        if (streamError !== null) {
          const detailText = humaniseStreamError(streamError);
          showError(chatFailureCopy(detailText, chatDownloadingRef.current, !gotIds && fromComposer));
          if (gotIds) patchTurn(chatId, userMessageId, { state: "error", errorDetail: detailText });
          else await failBeforeSave(detailText, null, null);
          setAnnouncement(detailText);
          // The request is the source of truth — reconcile the health banner now.
          refreshHealth();
          voiceOutcome = { kind: "error", copy: detailText };
          return;
        }

        if (modelError !== null) {
          // No errorDetail and no error line: the answer's own text already says it, once.
          patchTurn(chatId, userMessageId, { state: "error" });
          setAnnouncement(modelError);
          refreshHealth();
          voiceOutcome = { kind: "error", copy: modelError };
          return;
        }

        if (!sawDelta) {
          // Core saves this as an error answer, so the question stays.
          if (gotIds) patchTurn(chatId, userMessageId, { state: "error", errorDetail: EMPTY_ANSWER_COPY });
          else {
            await failBeforeSave(EMPTY_ANSWER_COPY, null, null);
          }
          setAnnouncement(EMPTY_ANSWER_COPY);
          voiceOutcome = { kind: "error", copy: EMPTY_ANSWER_COPY };
          return;
        }

        patchTurn(chatId, userMessageId, { state: "complete" });
        voiceOutcome = { kind: "complete" };
        setAnnouncement(`Lumogis answered: ${stripMarkdown(acc).slice(0, 200)}`);
        if (wowDismissOnSendRef.current) {
          wowDismissOnSendRef.current = false;
          void patchMeWowDismissed(client).catch(() => undefined);
        }
      } catch (err) {
        if (idled()) {
          if (gotIds) patchTurn(chatId, userMessageId, { state: "error", errorDetail: IDLE_TIMEOUT_COPY });
          else await failBeforeSave(IDLE_TIMEOUT_COPY, null, null);
          showError(
            chatFailureCopy(IDLE_TIMEOUT_COPY, chatDownloadingRef.current, !gotIds && fromComposer),
          );
          setAnnouncement(IDLE_TIMEOUT_COPY);
          voiceOutcome = { kind: "error", copy: IDLE_TIMEOUT_COPY };
        } else if (controller.signal.aborted) {
          if (replacing && !gotIds) dropTurn(chatId, userMessageId);
          else patchTurn(chatId, userMessageId, { state: "aborted" });
          setAnnouncement("Answer stopped");
          voiceOutcome = { kind: "stopped" };
          if (!gotIds && fromComposer && left()) lookAfterLeaving();
        } else {
          const detailText = describeError(err, { action: "get an answer" }).message;
          voiceOutcome = { kind: "error", copy: detailText };
          if (gotIds) {
            showError(chatFailureCopy(detailText, chatDownloadingRef.current, false));
            patchTurn(chatId, userMessageId, { state: "error", errorDetail: detailText });
          } else await failBeforeSave(detailText, null, null);
          refreshHealth();
        }
      } finally {
        // First thing: the loop hears that the turn is over. Only its NEXT send waits for the
        // page to be idle (`useVoiceSend`).
        opts.voice?.onEnd(voiceOutcome.kind, voiceOutcome.copy, voiceOutcome.code);
        watchdog.stop();
        releaseHeldChips();
        if (!looking) unnamedSendsRef.current.delete(keepOnClose);
        if (abortRef.current === controller) abortRef.current = null;
        setStreaming(false);
        setStreamStatus(null);
        // Any outcome: read the saved chat and the list again, and forget the draft.
        void invalidateConversation(queryClient, savedChatId());
        // LUM-1191: only the draft of the words that were sent; leaving the chat may have stored
        // newer ones.
        if (!restored && !keepDraft && fromComposer) {
          const sent = words.slice(0, DRAFT_MAX_CHARS);
          void getDraft(draftKey).then((d) => (d === sent ? deleteDraft(draftKey) : undefined));
        }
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
      setWebSearch,
      clearChipsForSend,
      client,
      closeDeletedChat,
      conversationId,
      detail,
      detailQ,
      directModel,
      dropTurn,
      input,
      keepHome,
      navigate,
      newChatProjectId,
      newestTurn,
      noteFirstSend,
      online,
      orphanChips,
      patchTurn,
      queryClient,
      recheckChips,
      refreshHealth,
      refreshModels,
      releaseChips,
      restoreChipsToComposer,
      sentTurns,
      setResearch,
      stick,
      streaming,
    ],
  );
  sendTurnRef.current = sendTurn;

  // --- online with names and numbers hidden (LUM-1127) -----------------------------
  const [onlinePanel, setOnlinePanel] = useState<OnlinePanel | null>(null);
  const [sentTextOf, setSentTextOf] = useState<string | null>(null);
  // Another chat: what was open belongs to the old one.
  useEffect(
    () => () => {
      setOnlinePanel(null);
      setSentTextOf(null);
    },
    [chatKey],
  );
  // Starts sentences; a model without a label in models.yaml carries its id ("claude").
  const modelName = useCallback(
    (id: string): string => {
      const label = models.find((m) => m.id === id)?.label ?? "The online model";
      return label.charAt(0).toUpperCase() + label.slice(1);
    },
    [models],
  );
  // The catalog's own entry, not the picker's: there the model is only listed to be asked this way.
  const usesSubscription = useCallback(
    (id: string): boolean => models.find((m) => m.id === id)?.subscription === true,
    [models],
  );

  const onSubmit = useCallback(
    async (e?: FormEvent<HTMLFormElement>): Promise<void> => {
      e?.preventDefault();
      const text = input.trim();
      if (temporary) {
        // LUM-1014: nothing is saved, no files, no draft; the hook owns the turn.
        if (text.length === 0 || !online || tmp.streaming) return;
        if (cleanedPicked) {
          setOnlinePanel({
            key: randomUuid(),
            chatKey,
            ask: {
              model,
              question: text,
              history: wireHistory(tmp.turns),
              temporary_chat_id: tmp.chatId,
            },
            question: text,
            replaces: null,
          });
          return;
        }
        setInput("");
        noteFirstSend();
        stick.attach();
        await tmp.send(text);
        return;
      }
      if (text.length === 0 && chatAttachments.chips.length === 0) return;
      // LUM-48: research takes the question alone; the line by the chips says so.
      if (researchOn && chatAttachments.chips.length > 0) return;
      // LUM-1017: a file that failed must be removed or retried first; one still being read is waited for.
      if (chatAttachments.failed().length > 0) {
        setBlockAttempted(true);
        return;
      }
      if (chatAttachments.pending().length > 0) {
        setWaitingIn(chatKey);
        return;
      }
      setBlockAttempted(false);
      const attached = chatAttachments.readyAttachments();
      // A message that is only files asks the obvious question; that text is saved as the question.
      const question = text.length > 0 ? text : emptyQuestion(attached.length);
      // LUM-48: a research question takes no online model, so there is no panel to check.
      if (cleanedPicked && !researchOn) {
        if (!online || streaming || !canSend) return;
        // The box keeps the text and the files until the member sends.
        const continued = activeSeed !== null && (detail?.messages.length ?? 0) === 0;
        setOnlinePanel({
          key: randomUuid(),
          chatKey,
          ask: continued
            ? null
            : {
                model,
                question,
                conversation_id: chatKey,
                ...(attached.length > 0 ? { attachment_ids: attached.map((a) => a.attachment_id) } : {}),
              },
          question,
          attachments: attached.length > 0 ? attached : undefined,
          replaces: null,
        });
        return;
      }
      await sendTurn({
        question,
        fromComposer: true,
        attachments: attached.length > 0 ? attached : undefined,
        ...(researchOn ? { research: true } : webOn ? { webSearch: true } : {}),
      });
    },
    [
      activeSeed,
      canSend,
      chatAttachments,
      chatKey,
      cleanedPicked,
      detail,
      input,
      model,
      noteFirstSend,
      online,
      researchOn,
      sendTurn,
      stick,
      streaming,
      temporary,
      tmp,
      webOn,
    ],
  );
  const submitRef = useRef(onSubmit);
  submitRef.current = onSubmit;

  // LUM-1041: a tapped suggestion is sent at once as the next question; the composer and its
  // draft stay as they are (ADR 303: a tap still sends). Focus moves to the composer only after
  // keyboard activation (the pressed button is gone), so a tap does not open the phone keyboard.
  // `stick.attach()` brings the new question into view above the box (LUM-1047 fix pass 2).
  const onFollowUp = useCallback(
    (text: string, viaKeyboard: boolean) => {
      // Not while a send waits for a file: that queued message would be dropped.
      if (!online || isStreaming || !canSend || waiting) return;
      clearFollowUps();
      noteFirstSend();
      stick.attach();
      if (temporary) void tmp.send(text);
      // A suggestion is written by a model from an answer: it never searches the web (LUM-56).
      else void sendTurn({ question: text, webSearch: false });
      if (viaKeyboard) composerRef.current?.focus();
    },
    [canSend, clearFollowUps, isStreaming, noteFirstSend, online, sendTurn, stick, temporary, tmp, waiting],
  );

  /** Every change to the composer text: the composer itself and hold-to-edit (LUM-1047 fix pass 2). */
  const setComposerText = useCallback(
    (next: string) => {
      // LUM-1041: the first keystroke aborts an in-flight follow-up request (shown ones stay).
      if (next !== input) cancelFollowUps();
      setInput(next);
      schedulePersistDraft(next);
    },
    [input, cancelFollowUps, schedulePersistDraft],
  );

  // LUM-1047 fix pass 2: press and hold a suggestion to put it in the box to edit instead of
  // sending it. A draft is never replaced: the suggestion goes on a new line after it. No
  // online or streaming guard on purpose: typing while an answer streams is allowed (LUM-1015),
  // and the suggestions are cleared whenever a stream starts. Not `applyComposerPrefill`: its
  // `suppressDraftHydrateRef` would skip the next chat's draft hydrate. Focus only after a
  // mouse hold: on a phone a focused box would hide the tab bar, and iOS opens no keyboard
  // without a tap of its own.
  const onFollowUpEdit = useCallback(
    (text: string, pointer: "mouse" | "touch" | "pen") => {
      const draft = inputMirrorRef.current;
      const next = draft.trim() === "" ? text : `${draft.replace(/\s+$/, "")}\n${text}`;
      setComposerText(next);
      clearFollowUps();
      if (pointer === "mouse") {
        // After the new value commits, so the caret lands at its end.
        requestAnimationFrame(() => {
          const el = composerRef.current;
          el?.focus();
          el?.setSelectionRange(next.length, next.length);
        });
      }
    },
    [setComposerText, clearFollowUps],
  );

  // The message that was waiting for a file goes by itself once every file is read. A file that
  // failed meanwhile, or none left, ends the wait instead.
  useEffect(() => {
    if (!waiting) return;
    if (failedNames.length > 0) {
      setWaitingIn(null);
      setBlockAttempted(true);
      return;
    }
    if (pendingNames.length > 0) return;
    setWaitingIn(null);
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
  // `askedId` is the question the button belongs to: another tab or device may have asked since.
  const regenerate = useCallback(async (askedId: string | null | undefined, askOnline = false, stayHome = false): Promise<void> => {
    if (streaming || regenerating.current) return;
    regenerating.current = true;
    try {
      const fresh = await freshChat();
      // Another chat was opened while this one was read.
      if (lastChatKeyRef.current !== chatKey) return;
      const target = fresh ? regenerateTarget(fresh.messages) : null;
      if (!fresh || !target) {
        setSubmitError(MESSAGE_NOT_FOUND_COPY);
        return;
      }
      if (target.message_id !== askedId) {
        setSubmitError(STALE_HISTORY_COPY);
        return;
      }
      // LUM-48: a research question is researched again ("Ask online" and "Answer at home" never).
      const research = !askOnline && !stayHome && answerResearched(fresh, target);
      await sendTurn({
        question: target.content,
        replace: { target: { messageId: target.message_id, seq: target.seq }, detail: fresh },
        attachments: target.attachments ?? undefined,
        ...(askOnline ? { routeHint: "cloud" as const } : {}),
        ...(research ? { research: true } : {}),
        // Search again only when the toggle is on and this answer was a searched one.
        ...(!stayHome && webOn && answerSearchedWeb(fresh, target) ? { webSearch: true } : {}),
        ...(stayHome ? { stayHome: true } : {}),
      });
    } finally {
      regenerating.current = false;
    }
  }, [chatKey, freshChat, sendTurn, streaming, webOn]);

  /** Ask the last question again online: the panel first (LUM-1127). */
  const previewLastQuestion = async (withModel: string): Promise<void> => {
    if (streaming || regenerating.current) return;
    regenerating.current = true;
    try {
      const fresh = await freshChat();
      // Another chat was opened while this one was read.
      if (lastChatKeyRef.current !== chatKey) return;
      const target = fresh ? regenerateTarget(fresh.messages) : null;
      if (!fresh || !target) {
        setSubmitError(MESSAGE_NOT_FOUND_COPY);
        return;
      }
      if (target.message_id !== lastAskedId) {
        setSubmitError(STALE_HISTORY_COPY);
        return;
      }
      setSubmitError(null);
      setOnlinePanel({
        key: randomUuid(),
        chatKey,
        ask: { model: withModel, question_message_id: target.message_id, conversation_id: chatKey },
        question: target.content,
        replaces: target.message_id,
        answeredAtHome: lastAnswerRow?.route?.path === "local",
      });
    } finally {
      regenerating.current = false;
    }
  };

  /** The member pressed Send in the panel: this, and only this, sends the approved text. */
  const sendApproved = async (panel: OnlinePanel, approved: ApprovedText): Promise<void> => {
    setOnlinePanel(null);
    if (temporary) {
      setInput("");
      noteFirstSend();
      stick.attach();
      await tmp.send(panel.question, approved);
      return;
    }
    if (panel.replaces === null) {
      await sendTurnRef.current?.({
        question: panel.question,
        fromComposer: true,
        attachments: panel.attachments,
        cleaned: approved,
      });
      return;
    }
    const fresh = await freshChat();
    if (lastChatKeyRef.current !== panel.chatKey) return;
    const target = fresh?.messages.find((m) => m.message_id === panel.replaces && m.role === "user");
    if (!fresh || !target) {
      setSubmitError(MESSAGE_NOT_FOUND_COPY);
      return;
    }
    await sendTurnRef.current?.({
      question: target.content,
      replace: { target: { messageId: target.message_id, seq: target.seq }, detail: fresh },
      attachments: target.attachments ?? undefined,
      cleaned: approved,
    });
  };

  /**
   * The question can't go online: ask the same one at home. `stayHome` is false only for a
   * command of Core, which Core must still read as one.
   */
  const answerAtHome = (panel: OnlinePanel, stayHome: boolean): void => {
    setOnlinePanel(null);
    if (panel.replaces !== null) {
      void regenerate(panel.replaces, false, stayHome);
    } else if (temporary) {
      setInput("");
      noteFirstSend();
      stick.attach();
      void tmp.send(panel.question, undefined, stayHome);
    } else {
      // No web search, also when it is on: the panel just said that this question stays home.
      void sendTurnRef.current?.({
        question: panel.question,
        fromComposer: true,
        attachments: panel.attachments,
        ...(stayHome ? { stayHome: true } : {}),
      });
    }
  };

  const sendEdit = useCallback(
    async (messageId: string, text: string): Promise<void> => {
      const question = text.trim();
      if (question.length === 0 || streaming) return;
      setEditing(null);
      const fresh = await freshChat();
      // Another chat was opened while this one was read.
      if (lastChatKeyRef.current !== chatKey) return;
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
        // An edit counts as typed: it searches while the toggle is on. An edited research
        // question is researched again (LUM-48).
        ...(answerResearched(fresh, target) ? { research: true } : webOn ? { webSearch: true } : {}),
      });
    },
    [chatKey, freshChat, sendTurn, streaming, webOn],
  );

  /** Retry a question Core never saved: the same `user_message_id`, so it cannot be saved twice. */
  const retryUnsent = useCallback(
    async (turn: InFlightTurn): Promise<void> => {
      if (streaming) return;
      const fresh = await freshChat();
      // Another chat was opened while this one was read.
      if (lastChatKeyRef.current !== chatKey) return;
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
        // The same question as first sent, while the toggle is still on.
        ...(webOn && turn.webSearch === true ? { webSearch: true } : {}),
        ...(turn.stayHome === true ? { stayHome: true } : {}),
        ...(turn.research === true ? { research: true } : {}),
      });
    },
    [chatKey, dropTurn, freshChat, sendTurn, streaming, webOn],
  );

  /**
   * LUM-1191: Retry on a stopped question without Core's id. Never saved, it is sent again with
   * the same id and nothing is replaced. `asSaved` runs when Core holds it, with the saved answer:
   * the page's own row never heard what it did.
   */
  const retryStopped = useCallback(
    async (
      turn: InFlightTurn,
      asSaved: (answer?: { steps: MessageStep[]; actionStarted?: boolean }) => void,
    ): Promise<void> => {
      if (streaming || regenerating.current) return;
      regenerating.current = true;
      let seen: TurnLook;
      let answer: { steps: MessageStep[]; actionStarted?: boolean } | undefined;
      try {
        seen = await lookForTurn(client, chatKey, turn.userMessageId);
        // Another message sent meanwhile: leave the stopped question as it is.
        if (abortRef.current !== null) return;
        const fresh = await freshChat();
        // Another chat was opened while this one was read.
        if (lastChatKeyRef.current !== chatKey || seen === "signed-out" || abortRef.current !== null) return;
        if (seen !== "saved") {
          void sendTurnRef.current?.({
            question: turn.question,
            userMessageId: turn.userMessageId,
            freshDetail: fresh ?? undefined,
            attachments: turn.attachments,
            ...(webOn && turn.webSearch === true ? { webSearch: true } : {}),
            ...(turn.stayHome === true ? { stayHome: true } : {}),
            ...(turn.research === true ? { research: true } : {}),
          });
          return;
        }
        if (conversationId !== undefined) {
          const asked = fresh?.messages.findIndex((m) => m.message_id === turn.userMessageId) ?? -1;
          // Unread, nobody knows whether asking again repeats an action.
          if (!fresh || asked < 0) {
            setSubmitError(MESSAGE_NOT_FOUND_COPY);
            return;
          }
          const saved = fresh.messages[asked + 1];
          // Core may still be writing it: what it will change is not known, so ask.
          answer = saved && { steps: saved.steps ?? [], actionStarted: !isFinalStatus(saved.status) };
        }
      } finally {
        regenerating.current = false;
      }
      // A new chat that was saved gets its address; a saved one asks again as usual.
      if (conversationId === undefined) void navigate(`/chat/${encodeURIComponent(chatKey)}`, { replace: true });
      else asSaved(answer);
    },
    [chatKey, client, conversationId, freshChat, navigate, streaming, webOn],
  );

  const continueAnswer = useCallback((): void => {
    if (temporary) void tmp.send(CONTINUE_QUESTION);
    else void sendTurn({ question: CONTINUE_QUESTION });
  }, [sendTurn, temporary, tmp]);

  // --- asking again: confirm when the answer ran a write action (LUM-1014) ------------
  const askRerun = useCallback(
    (answer: { steps: MessageStep[]; actionStarted?: boolean } | undefined, confirmLabel: string, run: () => void): void => {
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
  // A question's row id is its saved id, also while the page still sends it.
  const lastAskedId = lastAnswerRow && rows[rows.indexOf(lastAnswerRow) - 1]?.id;
  const answerAfter = (questionRowId: string): DisplayMessage | undefined => {
    const i = rows.findIndex((r) => r.id === questionRowId);
    const next = i >= 0 ? rows[i + 1] : undefined;
    return next?.role === "assistant" ? next : undefined;
  };
  const requestRegenerate = (confirmLabel: "Regenerate" | "Retry"): void => {
    // A stopped turn the page got no id for, also once the saved chat gave it one: the page
    // never heard what it did.
    const stopped =
      !temporary && lastAnswerRow?.status === "stopped"
        ? turns.find(
            (t, i) =>
              pageTurns[i]?.assistantMessageId === null &&
              lastAnswerRow.id === (t.assistantMessageId ?? `a_${t.userMessageId}`),
          )
        : undefined;
    if (stopped !== undefined) {
      void retryStopped(stopped, (answer) =>
        askRerun(answer, confirmLabel, () => void regenerate(stopped.userMessageId)),
      );
      return;
    }
    const route = lastAnswerRow?.route;
    if (!temporary && canAskCleaned && route?.path === "cleaned" && (cleanedPicked || model === AUTO_MODEL_ID)) {
      // Asked online the first time, so online again, with a new look at the text (LUM-1127).
      // A model at home picked since then answers at home, like any other Regenerate.
      const same = pickable.some((m) => m.id === route.model && m.cleaned === true);
      void previewLastQuestion(cleanedPicked ? model : same ? route.model : AUTO_MODEL_ID);
      return;
    }
    askRerun(lastAnswerRow, confirmLabel, () => void (temporary ? tmp.regenerate() : regenerate(lastAskedId)));
  };
  // LUM-878: "Ask online" makes a new version of the last local Auto answer, online.
  // LUM-1127: where only cleaned questions may go, the panel comes first. No tool runs there, so
  // nothing is done twice and there is nothing to confirm.
  const requestAskOnline = (): void => {
    if (autoCanGoOnline) askRerun(lastAnswerRow, "Ask online", () => void regenerate(lastAskedId, true));
    else void previewLastQuestion(AUTO_MODEL_ID);
  };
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

  // LUM-1049: a search result opens its chat at the matching message (`?m=`).
  const renderedMessageIds = useMemo(() => {
    const ids = new Set<string>();
    for (const r of rows) if (r.kind === "saved" && r.messageId !== null) ids.add(r.messageId);
    return ids;
  }, [rows]);
  const openAtMessage = useOpenAtMessage({
    conversationId,
    readOnly,
    detail,
    refetchDetail: detailQ.refetch,
    renderedMessageIds,
    stick,
    goToVersion,
    location,
    navigate,
  });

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
  const selectedModel = pickable.find((m) => m.id === model);
  // Only a model that says it cannot see photos gets the hint; an older server says nothing.
  const showBlindHint =
    selectedModel?.cleaned !== true &&
    selectedModel?.accepts_images === false && attachmentChips.some((c) => c.isImage || c.info?.kind === "image");
  const showBlock = blockAttempted && failedNames.length > 0;
  // LUM-878: an online model picked by name sees a photo as it is (Auto would keep it here).
  const onlinePhotoWarning =
    selectedModel !== undefined &&
    !isAutoModel(selectedModel) &&
    !selectedModel.is_local &&
    attachmentChips.some((c) => c.isImage || c.info?.kind === "image")
      ? selectedModel.cleaned === true
        ? "This photo stays home. Only text goes online."
        : `${selectedModel.label} will see this photo.`
      : null;

  // LUM-56: while "Search the web" is on for this chat, a pill says so and takes it off.
  // LUM-48: while a question is marked for deep research, web search is not sent with it, so
  // its pill is not shown.
  const webPill = researchOn ? (
    <div className="flex flex-col gap-0.5 p-1">
      <span
        data-testid="composer-research-pill"
        className="inline-flex items-center gap-1 self-start rounded-full border border-border bg-muted/40 py-0.5 pr-0.5 pl-2.5 text-xs text-foreground"
      >
        <BookOpenText className="size-3.5" aria-hidden="true" />
        Deep research
        <InfoTip about="deep research">{help.chat.research}</InfoTip>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label="Turn off deep research"
          onClick={() => setResearch(chatKey, false)}
        >
          <X aria-hidden="true" />
        </Button>
      </span>
      {attachmentChips.length > 0 ? (
        <p role="alert" className="m-0 px-1 text-xs text-destructive">
          {RESEARCH_NO_FILES}
        </p>
      ) : null}
    </div>
  ) : webOn ? (
    <div className="flex p-1">
      <span
        data-testid="composer-web-search-pill"
        className="inline-flex items-center gap-1 rounded-full border border-border bg-muted/40 py-0.5 pr-0.5 pl-2.5 text-xs text-foreground"
      >
        <Globe className="size-3.5" aria-hidden="true" />
        Web search on
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label="Turn off web search for this chat"
          onClick={() => setWebSearch(chatKey, false)}
        >
          <X aria-hidden="true" />
        </Button>
      </span>
    </div>
  ) : null;
  const chipsSlot =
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
            <Button type="button" variant="ghost" size="xs" onClick={() => setWaitingIn(null)}>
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
        {onlinePhotoWarning !== null ? (
          <p className="m-0 px-2 text-xs text-muted-foreground" data-testid="online-photo-warning">
            {onlinePhotoWarning}
          </p>
        ) : null}
      </div>
    ) : undefined;
  const attachmentsSlot =
    webPill !== null || chipsSlot !== undefined ? (
      <>
        {webPill}
        {chipsSlot}
      </>
    ) : undefined;

  // LUM-1048 (item 10): "+" opens the Add sheet (Camera, Photos, Files) on a touch screen
  // and a small menu (Photos, Files) with a mouse. Every path still calls `addFiles`.
  const attachButton = (
    <AddMenu
      limits={limits}
      onFiles={addFiles}
      extraRows={[
        {
          key: "library",
          label: LIBRARY_PICKER_TITLE,
          icon: FolderOpen,
          onSelect: () => setLibraryPickerOpen(true),
        },
        ...(webAvailable
          ? [
              {
                key: "web-search",
                label: "Search the web",
                icon: Globe,
                checked: webOn,
                description: WEB_SEARCH_ROW_DESCRIPTION,
                onSelect: () => setWebSearch(chatKey, !webOn),
              },
            ]
          : []),
        ...(researchAvailable
          ? [
              {
                key: "research",
                label: "Deep research",
                icon: BookOpenText,
                checked: researchOn,
                description: RESEARCH_ROW_DESCRIPTION,
                onSelect: () => setResearch(chatKey, !researchOn),
              },
            ]
          : []),
      ]}
    />
  );

  const composer = (
    <ChatComposer
      value={input}
      onChange={setComposerText}
      onSubmit={() => void onSubmit()}
      streaming={isStreaming}
      onStop={() => (temporary ? tmp.stop() : cancelStream())}
      sendDisabled={!online || !canSend || (researchOn && attachmentChips.length > 0)}
      describedBy={showSavedNote ? historyNoteId : undefined}
      textareaRef={composerRef}
      // LUM-1042: Talk is hidden wherever the composer cannot send (offline, a read-only shared
      // chat, a chat still loading), in a temporary chat, and where there is no speech-to-text.
      onTalk={
        !temporary && shell?.voice_available === true && voice.supported && online && canSend
          ? voice.open
          : undefined
      }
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
          autoOnlineOnly={autoOnlineOnly}
          models={pickable}
          value={model}
          onChange={(id) => setModel(chatKey, id)}
          disabled={isStreaming}
          error={modelError}
          onRetry={() => void refreshModels()}
        />
      }
      // LUM-1047 fix pass: a model error keeps the phone composer open, so its sentence and Retry show at rest.
      showModelAtRest={modelError !== null}
      maxRows={8}
    />
  );

  const footer = (
    <>
      <div className={STEPS_ASIDE}>
        {autoOnlineOnly && model === AUTO_MODEL_ID ? (
          <p data-testid="auto-online-only" className="m-0 text-center text-xs text-muted-foreground">
            {AUTO_ONLINE_ONLY_HINT}
          </p>
        ) : null}
        {catalogHasPrivacyBlock(pickable) ? <PrivacyBlockedHint surface="picker" /> : null}
        <PersonalInstructionsHint />
      </div>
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
      onOpenProject={(id) => {
        setChatsOpen(false);
        void navigate(`/chat/projects/${encodeURIComponent(id)}`);
      }}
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
      search={chatSearch}
      onSearchChange={setChatSearch}
      onOpenResult={(hit) => {
        setChatsOpen(false);
        void handleOpenChat(hit.conversation_id, chatHref(hit));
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
  // general starters otherwise), plus the library note when the library is empty — chips
  // first. While the chat model is still downloading, one line says so above the chips.
  const emptyRegion = (
    <>
      {chatDownloading ? <ModelDownloadStatus variant="line" /> : null}
      <WowGate libraryEmpty={libraryEmpty} onPrefillComposer={applyComposerPrefill} />
      {libraryEmpty ? <ChatLibraryNote /> : null}
      <FactOffersLine />
      <WeeklyOnlineLine />
    </>
  );

  const longChat = longChatByChat[chatKey] ?? "none";
  const showLongChatNotice =
    conversationId !== undefined && !readOnly && longChat !== "none" && !dismissedLongChat.has(chatKey) && !streaming;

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
      {libraryPickerOpen ? (
        <LibraryPicker
          client={client}
          open
          onOpenChange={setLibraryPickerOpen}
          description="Attach a document to this chat."
          onPick={(id) => attachLibraryDocumentChip(id)}
        />
      ) : null}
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
          archived={detail?.archived === true}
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
            <ChatsDrawer open={chatsOpen} onOpenChange={setChatsOpen}>
              {renderChatList("drawer")}
            </ChatsDrawer>
          }
        />

        {temporary ? <TemporaryChatBanner /> : null}

        {/* LUM-1040: the project this chat is in, from the saved chat once it exists and from the
            router state before. No label when the projects list does not hold it. */}
        {temporary ? null : (
          <ProjectChatLabel client={client} projectId={conversationId !== undefined ? (detail?.project_id ?? null) : newChatProjectId} />
        )}

        {!temporary && !readOnly && !isStreaming && conversationId !== undefined && detail?.archived === true ? (
          <ArchivedChatLine client={client} conversationId={conversationId} />
        ) : null}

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
              {openAtMessage.otherVersionId !== null ? (
                <div
                  role="status"
                  ref={scrollLineIntoView}
                  className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-sm"
                  data-testid="other-version-line"
                >
                  <span>The match is in another version of this message.</span>
                  <Button type="button" size="sm" variant="outline" disabled={branchBusy} onClick={openAtMessage.showThatVersion}>
                    Show that version
                  </Button>
                </div>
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
                    found={m.kind === "saved" && m.messageId !== null && m.messageId === openAtMessage.foundId}
                    models={models}
                    statusNote={m.status === "streaming" ? (temporary ? tmp.streamStatus : streamStatus) : null}
                    controls={{
                      // LUM-1191: a new chat's stopped question can be asked again too.
                      canChange:
                        (canChange && m.status !== "streaming") ||
                        (!temporary &&
                          conversationId === undefined &&
                          online &&
                          !streaming &&
                          m.status === "stopped" &&
                          m.messageId === null),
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
                      onFollowUpEdit,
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
                        // A copy made now would keep "I'm on it" for good.
                        !m.research &&
                        !m.search &&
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
                      // LUM-878: under the last answer Auto made on this computer, when online is allowed.
                      canAskOnline:
                        !temporary &&
                        (autoCanGoOnline || canAskCleaned) &&
                        m.kind === "saved" &&
                        m.id === lastAssistantId &&
                        m.route?.auto === true &&
                        m.route.path === "local" &&
                        m.model !== ANSWERED_BY_CORE &&
                        isFinalStatus(m.status) &&
                        canChange,
                      onAskOnline: requestAskOnline,
                      onSeeSent:
                        !temporary && conversationId !== undefined && m.route?.path === "cleaned" && m.messageId !== null
                          ? () => setSentTextOf(m.messageId)
                          : null,
                      onContinue: continueAnswer,
                      onEdit: () => key !== null && setEditing({ messageId: key, text: m.content }),
                      onEditSend: (text) => key !== null && requestEdit(m.id, key, text),
                      onEditCancel: () => setEditing(null),
                      homeVoice: shell?.home_voice_available === true,
                      conversationId: temporary ? null : (conversationId ?? null),
                      onSearchStopped: () => void detailQ.refetch(),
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
              {!temporary && !readOnly && !isStreaming && conversationId !== undefined && detail !== undefined ? (
                <ChatFactOffers conversationId={conversationId} />
              ) : null}
              </>
            )}
          </div>
        </div>
        {threadEmpty || stick.atBottom ? null : (
          // LUM-1047 fix pass (E3): a round arrow button; the name stays "Jump to latest".
          <Button
            type="button"
            variant="outline"
            size="icon"
            className="absolute bottom-2 left-1/2 -translate-x-1/2 rounded-full shadow-sm"
            aria-label="Jump to latest"
            title="Jump to latest"
            onClick={stick.jumpToLatest}
          >
            <ArrowDown aria-hidden="true" />
          </Button>
        )}
        </div>
        {/* LUM-1047 fix pass (E1): one ChatHome in both states, so the composer keeps one mount
            (and its focus) across the first send. Things beside the composer go in its slots. */}
        <ChatHome
          empty={threadEmpty}
          above={
            threadEmpty ? null : (
              <>
                {submitError !== null ? <ChatError message={submitError} /> : null}
                {showLongChatNotice ? (
                  <LongChatNotice
                    client={client}
                    conversationId={conversationId}
                    state={longChat}
                    // LUM-1040: the summary of a project chat starts its new chat in the same
                    // project, so the carried-over text stays inside the project's boundary.
                    onSeed={(seedMessages) =>
                      startNewChat({ seed: seedMessages, skipSummarise: true, projectId: detail?.project_id ?? null })
                    }
                    onPlainNewChat={() => startNewChat({ skipSummarise: true })}
                    onNewChat={() => startNewChat()}
                    onDismiss={() => setDismissedLongChat((prev) => new Set(prev).add(chatKey))}
                  />
                ) : null}
                {/* LUM-1038 (D10): the once-a-week "what went online" line, also on a reopened chat. */}
                {temporary ? null : (
                  <div className={STEPS_ASIDE}>
                    <WeeklyOnlineLine />
                  </div>
                )}
              </>
            )
          }
          composer={readOnly ? null : composer}
          after={threadEmpty && submitError !== null ? <ChatError message={submitError} /> : null}
          footer={footer}
          below={threadEmpty && !temporary ? emptyRegion : undefined}
        />
      </section>
      {temporary ? null : (
        <VoiceModeSheet
          voice={voice}
          webOn={webOn}
          webAvailable={webAvailable}
          onWebSearchChange={(on) => setWebSearch(chatKey, on)}
        />
      )}
      {onlinePanel !== null && onlinePanel.chatKey === chatKey ? (
        <OnlinePreviewDialog
          key={onlinePanel.key}
          client={client}
          ask={onlinePanel.ask}
          modelName={modelName}
          usesSubscription={usesSubscription}
          webSearchOn={webOn}
          online={online}
          onSend={(approved) => void sendApproved(onlinePanel, approved)}
          onAnswerAtHome={onlinePanel.answeredAtHome === true ? null : () => answerAtHome(onlinePanel, true)}
          // A command of Core goes the ordinary way; `answerAtHome` sends it so, without web search.
          onCommand={() => answerAtHome(onlinePanel, false)}
          onSwitchedOff={() => void refreshModels()}
          onClose={() => setOnlinePanel(null)}
        />
      ) : null}
      {sentTextOf !== null && conversationId !== undefined ? (
        <SentTextDialog
          client={client}
          conversationId={conversationId}
          messageId={sentTextOf}
          modelName={modelName}
          usesSubscription={usesSubscription}
          onClose={() => setSentTextOf(null)}
        />
      ) : null}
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
  /** The saved chat, for what is remembered about a card; null in a temporary chat. */
  conversationId: string | null;
  /** This member can change the chat now: writable, not streaming, online. */
  canChange: boolean;
  isLastAssistant: boolean;
  /** LUM-1041: suggested follow-ups under the latest complete answer, or null. */
  followUps: string[] | null;
  onFollowUp(text: string, viaKeyboard: boolean): void;
  /** LUM-1047 fix pass 2: a held suggestion goes into the composer instead of being sent. */
  onFollowUpEdit(text: string, pointer: "mouse" | "touch" | "pen"): void;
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
  /** LUM-878: "Ask online" under a local Auto answer. */
  canAskOnline: boolean;
  onAskOnline(): void;
  /** LUM-1127: "See what was sent" under an answer made from an approved text, or null. */
  onSeeSent: (() => void) | null;
  onContinue(): void;
  onEdit(): void;
  onEditSend(text: string): void;
  onEditCancel(): void;
  onRetryUnsent(): void;
  /** LUM-1042: Read aloud may use the household's voice when the device has none. */
  homeVoice: boolean;
  /** LUM-1211: Stop was taken for a search; read the chat again. */
  onSearchStopped: () => void;
}

/** Bring the other-version line into view when it appears (LUM-1049). */
function scrollLineIntoView(el: HTMLElement | null): void {
  el?.scrollIntoView?.({ block: "nearest" });
}

function MessageBubble({
  message,
  found = false,
  models,
  statusNote = null,
  controls,
}: {
  message: DisplayMessage;
  /** LUM-1049: a search result just scrolled to this message; it is ringed for a moment. */
  found?: boolean;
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
  const { client } = useAuth();
  const localVoice = useLocalVoiceAvailable() || controls.homeVoice;
  const reader = useReadAloud(message.id, { client, homeVoice: controls.homeVoice });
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
      // LUM-1049: the anchor a search result scrolls to (saved messages only).
      data-message-id={message.kind === "saved" && message.messageId !== null ? message.messageId : undefined}
      data-found={found ? "true" : undefined}
      className={cn(
        "group flex flex-col gap-1",
        isUser ? "items-end" : "items-start",
        found && "rounded-xl ring-2 ring-accent",
      )}
    >
      {/* Quiet header: no names (the side and the bubble say who wrote it), only the time. */}
      <header className={cn("flex items-baseline gap-2 text-xs text-muted-foreground", isUser && "justify-end")}>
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
                  <AnswerText
                    text={message.content}
                    rootRef={answerRef}
                    entryRefs={status === "streaming" ? undefined : message.entryRefs}
                  />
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
      {isAssistant && status !== "streaming" && status !== "error" ? (
        <CameraPictures pictures={picturesOf(message.steps)} route={message.route} />
      ) : null}
      {isAssistant && status !== "streaming" && (
        <div className="flex flex-wrap items-start gap-x-2">
          <AnswerLine
            route={message.route}
            model={message.model}
            catalog={models}
            sources={status === "error" ? [] : message.sources}
          />
          {controls.onSeeSent !== null ? (
            <Button
              type="button"
              variant="link"
              size="xs"
              className="mt-1 px-1 text-muted-foreground underline pointer-coarse:h-[44px]"
              onClick={controls.onSeeSent}
            >
              See what was sent
            </Button>
          ) : null}
        </div>
      )}
      {isAssistant && status !== "streaming" && message.factRefs !== undefined ? (
        <FactsUsed facts={message.factRefs} />
      ) : null}
      {isAssistant && status !== "streaming" && message.notes !== undefined
        ? message.notes.map((note) => (
            <p key={note} className="m-0 text-xs text-muted-foreground" role="status" data-testid="chat-attachment-note">
              {note}
            </p>
          ))
        : null}
      {isAssistant && status !== "streaming" && message.reminder !== undefined ? (
        <ReminderCard card={message.reminder} />
      ) : null}
      {isAssistant && status !== "streaming" && message.proposal ? (
        <ProposalCard proposal={message.proposal} conversationId={controls.conversationId} messageId={message.messageId} />
      ) : null}
      {isAssistant && message.search ? (
        <MarketSearchLine client={client} search={message.search} onStopped={controls.onSearchStopped} />
      ) : null}
      {isAssistant && message.research ? (
        <ResearchLine client={client} research={message.research} onStopped={controls.onSearchStopped} />
      ) : null}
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
      {isAssistant && (status === "stopped" || status === "error") && message.actionStarted === true && (
        <p className="m-0 text-xs text-muted-foreground" role="status">
          {ACTION_STARTED_COPY}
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
          routeText={isAssistant && message.route !== null ? routeText(message.route, models) : null}
          onAskOnline={isAssistant && controls.canAskOnline ? controls.onAskOnline : null}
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
          canRegenerate={
            message.unsent || (isAssistant && controls.canChange && controls.isLastAssistant && message.looking !== true)
          }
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
        <FollowUps items={controls.followUps} onPick={controls.onFollowUp} onEdit={controls.onFollowUpEdit} />
      ) : null}
    </article>
  );
}

interface ModelCatalogResult {
  models: ModelDescriptor[];
  /** LUM-1061: the household default (`default_model_id`); apply with `pickStartModel`. */
  defaultModelId: string | null;
  /** LUM-878: "Ask online" may be offered (`auto_can_go_online`). */
  autoCanGoOnline: boolean;
  /** Auto works, but only online (`auto_online_only`). */
  autoOnlineOnly: boolean;
  /** LUM-1127: online models to ask with names and numbers hidden (`cleaned_models`). */
  cleanedModelIds: string[];
  modelError: string | null;
  refreshModels(): Promise<void>;
}

export function useModelCatalog(client: ApiClient): ModelCatalogResult {
  const [models, setModels] = useState<ModelDescriptor[]>([]);
  const [defaultModelId, setDefaultModelId] = useState<string | null>(null);
  const [autoCanGoOnline, setAutoCanGoOnline] = useState(false);
  const [autoOnlineOnly, setAutoOnlineOnly] = useState(false);
  const [cleanedModelIds, setCleanedModelIds] = useState<string[]>([]);
  const [modelError, setModelError] = useState<string | null>(null);
  const refreshModels = useCallback(async (): Promise<void> => {
    setModelError(null);
    try {
      const res = await client.getJson<ModelsResponse>("/api/v1/models");
      setModels(res.models);
      setDefaultModelId(res.default_model_id ?? null);
      setAutoCanGoOnline(res.auto_can_go_online === true);
      setAutoOnlineOnly(res.auto_online_only === true);
      setCleanedModelIds(res.cleaned_models ?? []);
    } catch (err) {
      setModelError(describeError(err, { action: "load the models" }).message);
      setModels([]);
      setDefaultModelId(null);
      setAutoCanGoOnline(false);
      setAutoOnlineOnly(false);
      setCleanedModelIds([]);
    }
  }, [client]);

  useEffect(() => {
    void refreshModels();
  }, [refreshModels]);

  return useMemo(
    () => ({ models, defaultModelId, autoCanGoOnline, autoOnlineOnly, cleanedModelIds, modelError, refreshModels }),
    [models, defaultModelId, autoCanGoOnline, autoOnlineOnly, cleanedModelIds, modelError, refreshModels],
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
