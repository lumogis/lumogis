// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Server state for saved chats (LUM-994): the list and one chat's detail as
// TanStack Query hooks, plus the id of the chat that is open, kept in memory only.
//
// Chats are saved by Core as you go, so the page never keeps a transcript of its
// own. Nothing here may reach disk: the conversation query keys are NOT in the
// persistence allowlist (`pwa/queryPersistence.ts`, asserted by a Vitest), the
// open chat id is a module variable, and sign-out clears both (`auth/clientStateBoundary.ts`).

import {
  useInfiniteQuery,
  useQuery,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { useRef } from "react";

import type { ApiClient } from "../../api/client";
import {
  getConversation,
  listConversations,
  type ConversationDetail,
  type ConversationListResponse,
  type ConversationSection,
  type ConversationSummary,
  type ListConversationsParams,
} from "../../api/conversations";

/** Page size of the chat list; "Show more" loads the next page. */
export const CONVERSATION_PAGE_SIZE = 50;

export const conversationsQueryKey = ["conversations"] as const;
/**
 * The "mine" list keeps this exact key, so the optimistic rename and delete in
 * `useChatRowActions.ts` (exact-key `setQueryData`) need no change (LUM-1048).
 */
export const conversationListQueryKey = [...conversationsQueryKey, "list"] as const;
/** LUM-1048: other members' shared chats; prefix invalidation refreshes both lists. */
export const householdConversationListQueryKey = [...conversationListQueryKey, "household"] as const;

/** The caller's archived chats; under the list prefix, so every list refresh reaches it. */
export const archivedConversationListQueryKey = [...conversationListQueryKey, "archived"] as const;

/**
 * LUM-1049: chat search results. Shares the list prefix on purpose, so every
 * `invalidateQueries({ queryKey: conversationsQueryKey })` also refreshes search. Never
 * `setQueriesData` over `conversationsQueryKey`: search pages have another shape.
 */
export const conversationSearchQueryKey = [...conversationsQueryKey, "search"] as const;

export function conversationSectionQueryKey(section: ConversationSection) {
  return section === "household" ? householdConversationListQueryKey : conversationListQueryKey;
}
export function conversationDetailQueryKey(conversationId: string) {
  return [...conversationsQueryKey, "detail", conversationId] as const;
}

// --- the open chat, in memory ---------------------------------------------------

let lastOpenConversationId: string | null = null;

/** The chat that was open last, so a return to Chat reopens it. An id only; never on disk. */
export function getLastOpenConversationId(): string | null {
  return lastOpenConversationId;
}

export function setLastOpenConversationId(conversationId: string | null): void {
  lastOpenConversationId = conversationId;
}

// --- list -----------------------------------------------------------------------

function useConversationPages(
  client: ApiClient,
  queryKey: readonly unknown[],
  params: ListConversationsParams,
  enabled = true,
) {
  return useInfiniteQuery<
    ConversationListResponse,
    Error,
    InfiniteData<ConversationListResponse, string | undefined>,
    readonly unknown[],
    string | undefined
  >({
    queryKey,
    enabled,
    initialPageParam: undefined,
    queryFn: ({ pageParam, signal }) =>
      listConversations(client, { cursor: pageParam, limit: CONVERSATION_PAGE_SIZE, ...params }, signal),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    // A chat started or renamed on another device shows up when this tab regains focus.
    refetchOnWindowFocus: true,
  });
}

export function useConversationList(client: ApiClient, section: ConversationSection) {
  return useConversationPages(client, conversationSectionQueryKey(section), { section });
}

/** The archived chats, read only while they are on screen. */
export function useArchivedConversationList(client: ApiClient, enabled: boolean) {
  return useConversationPages(client, archivedConversationListQueryKey, { archived: true }, enabled);
}

/** Every loaded page of the list as one array, in the order Core sent it. */
export function flattenConversations(
  data: InfiniteData<ConversationListResponse, string | undefined> | undefined,
): ConversationSummary[] {
  return data?.pages.flatMap((p) => p.conversations) ?? [];
}

// --- detail ---------------------------------------------------------------------

/** Backoff while the last answer is still being written: 0.5 s, 1 s, 2 s, then 5 s. */
export const SETTLE_BACKOFF_MS = [500, 1000, 2000, 5000] as const;
/** After this long the wait stops; a focus refetch still picks the answer up. */
export const SETTLE_MAX_WAIT_MS = 2 * 60 * 1000;

/** True when the chat's newest message is an assistant answer Core is still writing. */
export function lastAnswerStreaming(detail: ConversationDetail | undefined): boolean {
  const messages = detail?.messages ?? [];
  if (messages.length === 0) return false;
  let last = messages[0]!;
  for (const m of messages) if (m.seq >= last.seq) last = m;
  return last.role === "assistant" && last.status === "streaming";
}

/**
 * Milliseconds until the next refetch while waiting for a saved answer to settle,
 * or `false` to stop. `fetchesSinceWaitStarted` is how many fetches have landed
 * since the wait began; the first interval is the first backoff step.
 */
export function settleRefetchInterval(
  streaming: boolean,
  fetchesSinceWaitStarted: number,
  waitedMs: number,
): number | false {
  if (!streaming) return false;
  if (waitedMs >= SETTLE_MAX_WAIT_MS) return false;
  const i = Math.min(Math.max(fetchesSinceWaitStarted, 0), SETTLE_BACKOFF_MS.length - 1);
  return SETTLE_BACKOFF_MS[i]!;
}

/** How often a chat is read while one of its answers waits for a marketplace search (LUM-1211)
 * or a research run (LUM-48). */
export const SEARCH_POLL_MS = 5000;

export interface UseConversationOptions {
  /**
   * Poll while the last answer is `streaming` (default true). The page turns it
   * off while it is itself streaming that answer: nothing to wait for then.
   */
  waitForSettle?: boolean;
}

/** One saved chat. Disabled while `conversationId` is null (a chat not saved yet). */
export function useConversation(
  client: ApiClient,
  conversationId: string | null,
  options: UseConversationOptions = {},
) {
  const waitForSettle = options.waitForSettle ?? true;
  // When the current wait began and how many fetches had landed by then.
  const wait = useRef<{ startedAt: number; baseCount: number } | null>(null);
  return useQuery({
    queryKey: conversationDetailQueryKey(conversationId ?? ""),
    queryFn: ({ signal }) => getConversation(client, conversationId!, signal),
    enabled: conversationId !== null,
    refetchOnWindowFocus: true,
    refetchInterval: (query) => {
      const streaming = waitForSettle && lastAnswerStreaming(query.state.data);
      // No upper limit: Core ends every search and every research run.
      const searching = query.state.data?.messages.some((m) => m.search || m.research) ? SEARCH_POLL_MS : false;
      if (!streaming) {
        wait.current = null;
        return searching;
      }
      wait.current ??= { startedAt: Date.now(), baseCount: query.state.dataUpdateCount };
      const settle = settleRefetchInterval(
        true,
        query.state.dataUpdateCount - wait.current.baseCount,
        Date.now() - wait.current.startedAt,
      );
      return settle === false ? searching : settle;
    },
  });
}

/** Refetch a chat's detail and the list (after a turn, a rename or a delete). */
export function invalidateConversation(queryClient: QueryClient, conversationId: string | null): Promise<unknown> {
  return Promise.all([
    conversationId === null
      ? Promise.resolve()
      : queryClient.invalidateQueries({ queryKey: conversationDetailQueryKey(conversationId) }),
    queryClient.invalidateQueries({ queryKey: conversationListQueryKey }),
    // A rename, delete or share shows in search at once (LUM-1049).
    queryClient.invalidateQueries({ queryKey: conversationSearchQueryKey }),
  ]);
}
