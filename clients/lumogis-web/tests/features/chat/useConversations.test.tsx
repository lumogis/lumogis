// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — saved-chat query hooks (LUM-994): keys, cursor paging, the wait for
// a saved answer to settle, the in-memory open-chat id, and the rule that no
// conversation query ever reaches disk. Which chats exist, their order and when a
// summary appears are proven in pytest (Core), not here.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../../src/api/client";
import type { ConversationDetail, ConversationMessage } from "../../../src/api/conversations";
import {
  PERSISTABLE_QUERY_KEY_PREFIXES,
  isPersistableQueryKey,
  shouldDehydrateQueryForPersist,
} from "../../../src/pwa/queryPersistence";
import {
  SETTLE_BACKOFF_MS,
  SETTLE_MAX_WAIT_MS,
  conversationDetailQueryKey,
  conversationListQueryKey,
  conversationsQueryKey,
  householdConversationListQueryKey,
  invalidateConversation,
  flattenConversations,
  getLastOpenConversationId,
  lastAnswerStreaming,
  setLastOpenConversationId,
  settleRefetchInterval,
  useConversation,
  useConversationList,
} from "../../../src/features/chat/useConversations";

const ID = "11111111-1111-4111-8111-111111111111";

function summary(id: string) {
  return { conversation_id: id, title: id, summary: "", ended_at: "2026-11-23T10:00:00Z", scope: "personal", message_count: 2 };
}

function msg(seq: number, role: ConversationMessage["role"], status: ConversationMessage["status"] = "complete"): ConversationMessage {
  return { message_id: `m${seq}`, seq, role, content: "x", status, created_at: "2026-11-23T10:00:00Z", model: null };
}

function detail(messages: ConversationMessage[]): ConversationDetail {
  return {
    conversation_id: ID,
    title: "t",
    summary: "",
    topics: [],
    entities: [],
    ended_at: "2026-11-23T10:00:00Z",
    scope: "personal",
    messages,
  };
}

function wrapperFor(qc: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  };
}

function newQc(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

beforeEach(() => setLastOpenConversationId(null));
afterEach(() => vi.useRealTimers());

describe("query keys and the persistence allowlist", () => {
  it("list and detail keys sit under one ['conversations'] prefix", () => {
    expect(conversationListQueryKey.slice(0, 1)).toEqual([...conversationsQueryKey]);
    expect(conversationDetailQueryKey(ID).slice(0, 1)).toEqual([...conversationsQueryKey]);
    expect(conversationDetailQueryKey(ID)).toContain(ID);
  });

  it("no conversation query key is persistable: transcripts never reach localStorage", () => {
    expect(isPersistableQueryKey(conversationsQueryKey)).toBe(false);
    expect(isPersistableQueryKey(conversationListQueryKey)).toBe(false);
    expect(isPersistableQueryKey(conversationDetailQueryKey(ID))).toBe(false);
    // Even a successful query is not dehydrated.
    for (const queryKey of [conversationListQueryKey, conversationDetailQueryKey(ID)]) {
      expect(shouldDehydrateQueryForPersist({ queryKey, state: { status: "success" } as never })).toBe(false);
    }
    // And nothing on the allowlist is a prefix of a conversation key.
    for (const prefix of PERSISTABLE_QUERY_KEY_PREFIXES) {
      expect(prefix[0]).not.toBe(conversationsQueryKey[0]);
    }
  });
});

describe("the open chat id", () => {
  it("is held in memory: set, read and cleared", () => {
    expect(getLastOpenConversationId()).toBeNull();
    setLastOpenConversationId(ID);
    expect(getLastOpenConversationId()).toBe(ID);
    setLastOpenConversationId(null);
    expect(getLastOpenConversationId()).toBeNull();
  });

  it("is never written to localStorage or sessionStorage", () => {
    setLastOpenConversationId(ID);
    const dump = JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage });
    expect(dump).not.toContain(ID);
  });
});

describe("useConversationList", () => {
  it("reads the first page, then the next one with its cursor ('Show more')", async () => {
    const getJson = vi
      .fn()
      .mockResolvedValueOnce({ conversations: [summary("a"), summary("b")], next_cursor: "cur-1" })
      .mockResolvedValueOnce({ conversations: [summary("c")], next_cursor: null });
    const client = { getJson } as unknown as ApiClient;
    const { result } = renderHook(() => useConversationList(client, "mine"), { wrapper: wrapperFor(newQc()) });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(getJson.mock.calls[0]![0]).toBe("/api/v1/conversations?limit=50&section=mine");
    expect(result.current.hasNextPage).toBe(true);

    await act(async () => {
      await result.current.fetchNextPage();
    });
    expect(getJson.mock.calls[1]![0]).toBe("/api/v1/conversations?limit=50&cursor=cur-1&section=mine");
    await waitFor(() =>
      expect(flattenConversations(result.current.data).map((c) => c.conversation_id)).toEqual(["a", "b", "c"]),
    );
    expect(result.current.hasNextPage).toBe(false);
  });

  // LUM-1048: two sections, two keys; "mine" keeps the exact old key (useChatRowActions'
  // exact-key setQueryData), "household" appends to it so prefix invalidation hits both.
  it("the mine key is ['conversations','list']; household appends 'household' and sends section=household", async () => {
    expect([...conversationListQueryKey]).toEqual(["conversations", "list"]);
    expect([...householdConversationListQueryKey]).toEqual(["conversations", "list", "household"]);
    const getJson = vi.fn().mockResolvedValue({ conversations: [], next_cursor: null });
    const client = { getJson } as unknown as ApiClient;
    const qc = newQc();
    const { result } = renderHook(() => useConversationList(client, "household"), { wrapper: wrapperFor(qc) });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(getJson.mock.calls[0]![0]).toBe("/api/v1/conversations?limit=50&section=household");
    expect(qc.getQueryData(householdConversationListQueryKey)).toBeDefined();
  });

  it("invalidateConversation refetches both sections", async () => {
    const getJson = vi.fn().mockResolvedValue({ conversations: [], next_cursor: null });
    const client = { getJson } as unknown as ApiClient;
    const qc = newQc();
    const wrapper = wrapperFor(qc);
    const mine = renderHook(() => useConversationList(client, "mine"), { wrapper });
    const household = renderHook(() => useConversationList(client, "household"), { wrapper });
    await waitFor(() => expect(mine.result.current.isSuccess && household.result.current.isSuccess).toBe(true));
    getJson.mockClear();
    await act(async () => {
      await invalidateConversation(qc, null);
    });
    const urls = getJson.mock.calls.map((c) => c[0] as string);
    expect(urls).toContain("/api/v1/conversations?limit=50&section=mine");
    expect(urls).toContain("/api/v1/conversations?limit=50&section=household");
  });
});

describe("lastAnswerStreaming and settleRefetchInterval", () => {
  it("is true only when the newest message (by seq) is an assistant answer still streaming", () => {
    expect(lastAnswerStreaming(undefined)).toBe(false);
    expect(lastAnswerStreaming(detail([]))).toBe(false);
    expect(lastAnswerStreaming(detail([msg(1, "user"), msg(2, "assistant", "streaming")]))).toBe(true);
    // Order is by seq, not array position.
    expect(lastAnswerStreaming(detail([msg(2, "assistant", "streaming"), msg(1, "user")]))).toBe(true);
    expect(lastAnswerStreaming(detail([msg(1, "user"), msg(2, "assistant", "complete")]))).toBe(false);
    expect(lastAnswerStreaming(detail([msg(1, "user"), msg(2, "assistant", "stopped")]))).toBe(false);
    expect(lastAnswerStreaming(detail([msg(1, "assistant", "streaming"), msg(2, "user")]))).toBe(false);
  });

  it("steps 0.5 s, 1 s, 2 s, then 5 s, and stops after two minutes", () => {
    expect(SETTLE_BACKOFF_MS).toEqual([500, 1000, 2000, 5000]);
    expect([0, 1, 2, 3, 4, 9].map((n) => settleRefetchInterval(true, n, 1000))).toEqual([500, 1000, 2000, 5000, 5000, 5000]);
    expect(settleRefetchInterval(true, 3, SETTLE_MAX_WAIT_MS - 1)).toBe(5000);
    expect(settleRefetchInterval(true, 3, SETTLE_MAX_WAIT_MS)).toBe(false);
    expect(settleRefetchInterval(false, 0, 0)).toBe(false);
  });
});

describe("useConversation", () => {
  it("does not fetch while the chat has no id (a chat not saved yet)", async () => {
    const getJson = vi.fn();
    const client = { getJson } as unknown as ApiClient;
    const { result } = renderHook(() => useConversation(client, null), { wrapper: wrapperFor(newQc()) });
    await act(async () => {
      await Promise.resolve();
    });
    expect(getJson).not.toHaveBeenCalled();
    expect(result.current.fetchStatus).toBe("idle");
  });

  it("refetches on a backoff while the last answer is streaming, and stops once it settles", async () => {
    vi.useFakeTimers();
    const streamingDetail = detail([msg(1, "user"), msg(2, "assistant", "streaming")]);
    const doneDetail = detail([msg(1, "user"), msg(2, "assistant", "complete")]);
    const getJson = vi
      .fn()
      .mockResolvedValueOnce(streamingDetail)
      .mockResolvedValueOnce(streamingDetail)
      .mockResolvedValueOnce(streamingDetail)
      .mockResolvedValueOnce(streamingDetail)
      .mockResolvedValue(doneDetail);
    const client = { getJson } as unknown as ApiClient;
    renderHook(() => useConversation(client, ID), { wrapper: wrapperFor(newQc()) });

    await vi.advanceTimersByTimeAsync(0);
    expect(getJson).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(499);
    expect(getJson).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1); // 0.5 s
    expect(getJson).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1000); // then 1 s
    expect(getJson).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(2000); // then 2 s
    expect(getJson).toHaveBeenCalledTimes(4);
    await vi.advanceTimersByTimeAsync(5000); // then 5 s: this fetch returns the settled answer
    expect(getJson).toHaveBeenCalledTimes(5);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(getJson).toHaveBeenCalledTimes(5);
  });

  it("gives up after two minutes of a still-streaming answer", async () => {
    vi.useFakeTimers();
    const getJson = vi.fn().mockResolvedValue(detail([msg(1, "user"), msg(2, "assistant", "streaming")]));
    const client = { getJson } as unknown as ApiClient;
    renderHook(() => useConversation(client, ID), { wrapper: wrapperFor(newQc()) });

    await vi.advanceTimersByTimeAsync(SETTLE_MAX_WAIT_MS + 10_000);
    const callsAtGiveUp = getJson.mock.calls.length;
    expect(callsAtGiveUp).toBeGreaterThan(4);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(getJson).toHaveBeenCalledTimes(callsAtGiveUp);
  });

  it("does not poll when the page asks it not to (this page is streaming the answer itself)", async () => {
    vi.useFakeTimers();
    const getJson = vi.fn().mockResolvedValue(detail([msg(1, "user"), msg(2, "assistant", "streaming")]));
    const client = { getJson } as unknown as ApiClient;
    renderHook(() => useConversation(client, ID, { waitForSettle: false }), { wrapper: wrapperFor(newQc()) });

    await vi.advanceTimersByTimeAsync(30_000);
    expect(getJson).toHaveBeenCalledTimes(1);
  });

  it("never polls a chat whose answers are all final", async () => {
    vi.useFakeTimers();
    const getJson = vi.fn().mockResolvedValue(detail([msg(1, "user"), msg(2, "assistant", "complete")]));
    const client = { getJson } as unknown as ApiClient;
    renderHook(() => useConversation(client, ID), { wrapper: wrapperFor(newQc()) });

    await vi.advanceTimersByTimeAsync(30_000);
    expect(getJson).toHaveBeenCalledTimes(1);
  });
});
