// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — `postChatFollowUps` (LUM-1041): clips to the request caps before sending,
// keeps at most three strings.

import { describe, expect, it, vi } from "vitest";

import { postChatFollowUps } from "../../src/api/chatFollowUps";
import { ApiClient } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";

function makeClient(fetchImpl: typeof fetch): ApiClient {
  return new ApiClient({ tokens: new AccessTokenStore(), fetchImpl });
}

function okJson(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function sentBody(fetchImpl: ReturnType<typeof vi.fn>): Record<string, string> {
  const [, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
  return JSON.parse(init.body as string);
}

describe("postChatFollowUps", () => {
  it("POSTs model, question and answer to /api/v1/chat/followups with the signal", async () => {
    const fetchImpl = vi.fn(async () => okJson({ suggestions: ["Why?"], skipped: null }));
    const ctrl = new AbortController();
    const out = await postChatFollowUps(
      makeClient(fetchImpl as unknown as typeof fetch),
      { model: "llama", question: "q", answer: "a" },
      ctrl.signal,
    );
    expect(out).toEqual(["Why?"]);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toContain("/api/v1/chat/followups");
    expect(init.method).toBe("POST");
    expect(init.signal).toBe(ctrl.signal);
    expect(sentBody(fetchImpl)).toEqual({ model: "llama", question: "q", answer: "a" });
  });

  it("clips a 9,000-char question and a 40,000-char answer to 8,000 and 32,000", async () => {
    const fetchImpl = vi.fn(async () => okJson({ suggestions: [], skipped: null }));
    await postChatFollowUps(
      makeClient(fetchImpl as unknown as typeof fetch),
      { model: "m", question: "q".repeat(9_000), answer: "a".repeat(40_000) },
      new AbortController().signal,
    );
    const body = sentBody(fetchImpl);
    expect(body.question.length).toBe(8_000);
    expect(body.answer.length).toBe(32_000);
  });

  it("keeps at most three strings and drops non-strings", async () => {
    const fetchImpl = vi.fn(async () =>
      okJson({ suggestions: ["A?", 1, null, "B?", "C?", "D?"], skipped: null }),
    );
    const out = await postChatFollowUps(
      makeClient(fetchImpl as unknown as typeof fetch),
      { model: "m", question: "q", answer: "a" },
      new AbortController().signal,
    );
    expect(out).toEqual(["A?", "B?", "C?"]);
  });

  it("rejects on a server error (the hook swallows it)", async () => {
    const fetchImpl = vi.fn(async () => new Response("boom", { status: 500 }));
    await expect(
      postChatFollowUps(
        makeClient(fetchImpl as unknown as typeof fetch),
        { model: "m", question: "q", answer: "a" },
        new AbortController().signal,
      ),
    ).rejects.toBeTruthy();
  });
});
