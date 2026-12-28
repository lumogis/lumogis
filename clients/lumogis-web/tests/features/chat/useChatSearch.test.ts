// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ApiError } from "../../../src/api/client";
import { searchConversations } from "../../../src/api/conversations";
import { chatHref, chatSearchError, errorCodeOf, hasTrigram, isSearchBusy, titlesOnly, useChatSearch } from "../../../src/features/chat/useChatSearch";
import { hit, searchSetup } from "./chatSearchHarness";

describe("chat search helpers (LUM-1049)", () => {
  it("W2 searchConversations builds the URL and adds the cursor only when given", async () => {
    const ctx = searchSetup(() => ({ results: [], next_cursor: null }));
    await searchConversations(ctx.client, { q: "roof quote", limit: 5 });
    await searchConversations(ctx.client, { q: "roof", limit: 20, cursor: "c|1" });
    expect(ctx.urls[0]!.pathname + ctx.urls[0]!.search).toBe("/api/v1/conversations/search?q=roof+quote&limit=5");
    expect(ctx.urls[1]!.searchParams.get("cursor")).toBe("c|1");
  });

  it("W3 chatHref carries the message for the owner's own hit only", () => {
    const own = hit();
    expect(chatHref(own)).toBe(`/chat/${own.conversation_id}?m=m-1`);
    expect(chatHref(hit({ match: { field: "title", message_id: null } }))).toBe(`/chat/${own.conversation_id}`);
    expect(chatHref(hit({ is_owner: false }))).toBe(`/chat/${own.conversation_id}`); // a forged message_id
  });

  it("W4 chatSearchError names too many words; everything else is the failed line", () => {
    const tooMany = new ApiError(422, JSON.stringify({ detail: { error: "too_many_words" } }));
    expect(chatSearchError(tooMany)).toBe("Use 8 words or fewer.");
    expect(chatSearchError(new ApiError(503, JSON.stringify({ detail: { error: "search_unavailable" } })))).toBe(
      "Chats couldn't be searched right now.",
    );
    expect(chatSearchError(new TypeError("network"))).toBe("Chats couldn't be searched right now.");
    expect(errorCodeOf(tooMany)).toBe("too_many_words");
    expect(isSearchBusy(new ApiError(503, JSON.stringify({ detail: { error: "search_busy" } })))).toBe(true);
    expect(isSearchBusy(new ApiError(500, JSON.stringify({ detail: { error: "search_busy" } })))).toBe(false);
  });

  it("hasTrigram mirrors Core: a run of three letters or digits", () => {
    for (const w of ["roof", "abc", "x123", "Straße", "日本語"]) expect(hasTrigram(w), w).toBe(true);
    for (const w of ["ab", "50%", "a_b", "c++", "e.g.", "I/O", "ab-cd", "...", "£4"]) expect(hasTrigram(w), w).toBe(false);
    expect(titlesOnly("ab")).toBe(true);
    expect(titlesOnly("ab roofer")).toBe(false);
  });

  it("keeps the previous rows for new words, never for another project", async () => {
    const ctx = searchSetup(() => ({ results: [hit()], next_cursor: null }));
    const { result, rerender } = renderHook(
      ({ term, projectId }) => useChatSearch(ctx.client, term, 5, true, projectId),
      { wrapper: ctx.wrap, initialProps: { term: "roof", projectId: "p1" } },
    );
    await waitFor(() => expect(result.current.data).toBeDefined());
    rerender({ term: "roofer", projectId: "p1" });
    expect(result.current.data).toBeDefined();
    await waitFor(() => expect(result.current.isPlaceholderData).toBe(false));
    rerender({ term: "roofer", projectId: "p2" });
    expect(result.current.data).toBeUndefined();
  });
});
