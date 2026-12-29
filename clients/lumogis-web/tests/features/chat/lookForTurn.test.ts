// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { lookForTurn } from "../../../src/features/chat/lookForTurn";

afterEach(() => {
  vi.useRealTimers();
});

describe("lookForTurn (LUM-1191)", () => {
  it("a read that never answers ends as unknown after about 5 seconds", async () => {
    vi.useFakeTimers();
    // As a browser's fetch: it rejects only when the request is aborted.
    const fetchImpl = (_: RequestInfo, init?: RequestInit): Promise<Response> =>
      new Promise((_resolve, reject) =>
        init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
      );
    const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as typeof fetch });
    const look = lookForTurn(client, "chat-1", "message-1");

    await vi.advanceTimersByTimeAsync(5000);

    await expect(Promise.race([look, Promise.resolve("still waiting")])).resolves.toBe("unknown");
  });
});
