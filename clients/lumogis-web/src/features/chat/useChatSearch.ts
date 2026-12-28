// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Chat search (LUM-1049): the words of the member's own chats, as you type. One hook for the
// Search page's Chats group and the chat list. Chats are saved on the server only, so there is
// nothing to search offline: no request goes out while the device is offline.

import { useInfiniteQuery } from "@tanstack/react-query";

import { ApiError, type ApiClient } from "../../api/client";
import {
  searchConversations,
  type ConversationSearchHit,
  type ConversationSearchResponse,
} from "../../api/conversations";
import { conversationSearchQueryKey } from "./useConversations";

export { conversationSearchQueryKey };

/** The Web side of Core's `has_trigram`: a run of three letters or digits searches inside chats. */
export function hasTrigram(word: string): boolean {
  return /[\p{L}\p{N}]{3}/u.test(word);
}

/** True when no word of the search can look inside chat messages (titles only then). */
export function titlesOnly(term: string): boolean {
  const words = term.split(/\s+/u).filter((w) => w !== "");
  return words.length > 0 && !words.some(hasTrigram);
}

/** A result opens the chat, at the matching message when it is the member's own chat. */
export function chatHref(hit: ConversationSearchHit): string {
  const base = `/chat/${encodeURIComponent(hit.conversation_id)}`;
  const messageId = hit.match.message_id;
  if (hit.is_owner && messageId) {
    return `${base}?${new URLSearchParams({ m: messageId }).toString()}`;
  }
  return base;
}

/** The `error` of a Core error body (`{"detail": {"error": "..."}}`), when there is one. */
export function errorCodeOf(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null;
  try {
    const body = JSON.parse(err.detail) as { detail?: { error?: unknown } };
    const code = body?.detail?.error;
    return typeof code === "string" ? code : null;
  } catch {
    return null;
  }
}

export function isSearchBusy(err: unknown): boolean {
  return err instanceof ApiError && err.status === 503 && errorCodeOf(err) === "search_busy";
}

export const CHAT_SEARCH_FAILED = "Chats couldn't be searched right now.";

export function chatSearchError(err: unknown): string {
  return errorCodeOf(err) === "too_many_words" ? "Use 8 words or fewer." : CHAT_SEARCH_FAILED;
}

export function useChatSearch(
  client: ApiClient,
  term: string,
  pageSize: number,
  online: boolean,
  /** LUM-1040: search one project only; leave out for "All projects". */
  projectId?: string,
) {
  return useInfiniteQuery<ConversationSearchResponse, Error, { pages: ConversationSearchResponse[] }, readonly unknown[], string | null>({
    queryKey: [...conversationSearchQueryKey, term, pageSize, projectId ?? null],
    queryFn: ({ pageParam, signal }) =>
      searchConversations(client, { q: term, limit: pageSize, cursor: pageParam, projectId }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: term !== "" && online,
    // Kept for new words only: another project's chats must not stay clickable.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[previousQuery.queryKey.length - 1] === (projectId ?? null) ? previous : undefined,
    staleTime: 30_000,
    // 503 search_busy (a search of yours is still running) is retried quietly twice, a second
    // apart, while the previous rows stay on screen; every other error shows at once.
    retry: (failures, err) => isSearchBusy(err) && failures < 2,
    retryDelay: 1000,
  });
}
