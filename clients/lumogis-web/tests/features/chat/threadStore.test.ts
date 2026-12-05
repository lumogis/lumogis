// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — what is left of the per-tab thread store (LUM-994): the one-time
// legacy reader and the sign-out wipe of its key. The reducer, the hook and the
// title rule are gone: chats are saved on the server.

import { describe, expect, it } from "vitest";

import { clearPersistedThreads, readLegacyThreads } from "../../../src/features/chat/threadStore";

const KEY = "lumogis-chat-threads";

function legacyPayload(threads: unknown[]): string {
  return JSON.stringify({ v: 1, state: { threads, activeId: null } });
}

describe("readLegacyThreads", () => {
  it("returns null when this tab holds no threads", () => {
    expect(readLegacyThreads()).toBeNull();
  });

  it("reads the threads an older build stored, keeping only what the upload needs", () => {
    sessionStorage.setItem(
      KEY,
      legacyPayload([
        {
          id: "t1",
          title: "Roof",
          model: "llama",
          createdAt: 1,
          updatedAt: 2,
          messages: [
            { id: "u_1", role: "user", content: "Hi", createdAt: 1 },
            { id: "a_1", role: "assistant", content: "Hello", createdAt: 2, status: "complete", sources: ["x.pdf"] },
          ],
        },
      ]),
    );
    expect(readLegacyThreads()).toEqual([
      {
        id: "t1",
        title: "Roof",
        model: "llama",
        messages: [
          { id: "u_1", role: "user", content: "Hi" },
          { id: "a_1", role: "assistant", content: "Hello", status: "complete" },
        ],
      },
    ]);
  });

  it("drops a message or thread of an unrecognised shape instead of throwing", () => {
    sessionStorage.setItem(
      KEY,
      legacyPayload([
        { id: "t1", messages: [{ id: "u_1", role: "robot", content: "x" }, { id: 7 }, { id: "u_2", role: "user", content: "ok" }] },
        "not a thread",
        { messages: [] },
      ]),
    );
    expect(readLegacyThreads()).toEqual([
      { id: "t1", title: "New chat", model: "", messages: [{ id: "u_2", role: "user", content: "ok" }] },
    ]);
  });

  it("returns null for a payload in another version or shape, and for invalid JSON", () => {
    sessionStorage.setItem(KEY, JSON.stringify({ v: 2, state: { threads: [] } }));
    expect(readLegacyThreads()).toBeNull();
    sessionStorage.setItem(KEY, JSON.stringify({ v: 1, threads: [{ id: "t" }] }));
    expect(readLegacyThreads()).toBeNull();
    sessionStorage.setItem(KEY, "{not json");
    expect(readLegacyThreads()).toBeNull();
  });

  it("returns null when storage is unavailable (sandboxed iframe, SSR)", () => {
    expect(readLegacyThreads(null)).toBeNull();
  });
});

describe("clearPersistedThreads (LUM-886)", () => {
  it("removes only lumogis-chat-threads", () => {
    sessionStorage.setItem("lumogis-chat-threads", "{}");
    sessionStorage.setItem("lumogis_login_flash", "keep me");
    expect(clearPersistedThreads()).toBe(true);
    expect(sessionStorage.getItem("lumogis-chat-threads")).toBeNull();
    expect(sessionStorage.getItem("lumogis_login_flash")).toBe("keep me");
  });

  it("returns false when removal throws", () => {
    const storage = {
      removeItem: () => {
        throw new Error("denied");
      },
    } as unknown as Storage;
    expect(clearPersistedThreads(storage)).toBe(false);
  });
});
