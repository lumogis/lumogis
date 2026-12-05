// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — one-time upload of an open tab's old threads (LUM-994). The HTTP
// layer is faked at `fetch`, the way Core answers it: 404 for a chat that is gone,
// 503 when it is down. Whether Core numbers the messages in arrival order is
// proven in pytest (the trigger-assigned `seq`), not here.

import { beforeEach, describe, expect, it } from "vitest";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { uploadLegacyThreads } from "../../../src/features/chat/legacyThreadUpload";

const KEY = "lumogis-chat-threads";
const U1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1";
const A1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2";
const U2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1";
const T1 = "11111111-1111-4111-8111-111111111111";
const T2 = "22222222-2222-4222-8222-222222222222";

interface Req {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

function thread(id: string, messages: unknown[], title = `Chat ${id.slice(0, 1)}`) {
  return { id, title, model: "llama", createdAt: 1, updatedAt: 2, messages };
}

function store(threads: unknown[]): void {
  sessionStorage.setItem(KEY, JSON.stringify({ v: 1, state: { threads, activeId: null } }));
}

/** An ApiClient whose network is a script: it records every request and how many were in flight at once. */
function fakeCore(respond: (req: Req) => number = () => 200) {
  const requests: Req[] = [];
  let inFlight = 0;
  let maxInFlight = 0;
  const fetchImpl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    const req: Req = {
      method: init?.method ?? "GET",
      path: new URL(String(input), "http://x").pathname,
      body: typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null,
    };
    requests.push(req);
    await new Promise((r) => setTimeout(r, 1));
    inFlight -= 1;
    const status = respond(req);
    return new Response(status === 200 ? JSON.stringify({}) : JSON.stringify({ detail: "x" }), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  };
  const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl: fetchImpl as unknown as typeof fetch });
  return { client, requests, maxInFlight: () => maxInFlight };
}

const twoMessages = [
  { id: `u_${U1}`, role: "user", content: "Hello", createdAt: 1 },
  { id: `a_${A1}`, role: "assistant", content: "Hi there", createdAt: 2, status: "complete" },
];

beforeEach(() => sessionStorage.clear());

describe("uploadLegacyThreads", () => {
  it("does nothing when the tab holds no old threads", async () => {
    const { client, requests } = fakeCore();
    await uploadLegacyThreads(client);
    expect(requests).toEqual([]);
  });

  it("uploads each thread one after the other: the chat, then its messages in order", async () => {
    store([
      thread(T1, twoMessages),
      thread(T2, [{ id: `u_${U2}`, role: "user", content: "Second chat", createdAt: 3 }]),
    ]);
    const { client, requests, maxInFlight } = fakeCore();

    await uploadLegacyThreads(client);

    expect(requests.map((r) => `${r.method} ${r.path}`)).toEqual([
      `PUT /api/v1/conversations/${T1}`,
      `POST /api/v1/conversations/${T1}/messages`,
      `POST /api/v1/conversations/${T1}/messages`,
      `PUT /api/v1/conversations/${T2}`,
      `POST /api/v1/conversations/${T2}/messages`,
    ]);
    expect(maxInFlight()).toBe(1);
    expect(requests[0]!.body).toEqual({ title: "Chat 1", model: "llama" });
    expect(requests[1]!.body).toMatchObject({ message_id: U1, role: "user", content: "Hello", model: "llama" });
    expect(requests[2]!.body).toMatchObject({ message_id: A1, role: "assistant", content: "Hi there" });
  });

  it("removes the key once every upload succeeded", async () => {
    store([thread(T1, twoMessages)]);
    const { client } = fakeCore();
    await uploadLegacyThreads(client);
    expect(sessionStorage.getItem(KEY)).toBeNull();
  });

  it("leaves out a thread with no messages, and an answer that did not finish or says nothing", async () => {
    store([
      thread(T2, []),
      thread(T1, [
        { id: `u_${U1}`, role: "user", content: "Hello", createdAt: 1 },
        { id: "a_x", role: "assistant", content: "half an ans", createdAt: 2, status: "aborted" },
        { id: "a_y", role: "assistant", content: "boom", createdAt: 2, status: "error" },
        { id: "a_z", role: "assistant", content: "   ", createdAt: 2, status: "complete" },
        { id: `a_${A1}`, role: "assistant", content: "Fine", createdAt: 2, status: "complete" },
      ]),
    ]);
    const { client, requests } = fakeCore();

    await uploadLegacyThreads(client);

    expect(requests.map((r) => `${r.method} ${r.path}`)).toEqual([
      `PUT /api/v1/conversations/${T1}`,
      `POST /api/v1/conversations/${T1}/messages`,
      `POST /api/v1/conversations/${T1}/messages`,
    ]);
    expect(requests.slice(1).map((r) => r.body!.content)).toEqual(["Hello", "Fine"]);
    expect(sessionStorage.getItem(KEY)).toBeNull();
  });

  it("keeps the key when a request fails with 503, still tries the other threads, and a later run finishes the job", async () => {
    store([thread(T1, twoMessages), thread(T2, [{ id: `u_${U2}`, role: "user", content: "Second", createdAt: 3 }])]);
    let down = true;
    const { client, requests } = fakeCore((req) => (down && req.path.endsWith(`${T1}/messages`) ? 503 : 200));

    await uploadLegacyThreads(client);

    // The first thread stopped at its first failed message (a later message must not jump the queue)…
    expect(requests.filter((r) => r.path.includes(T1)).map((r) => r.method)).toEqual(["PUT", "POST"]);
    // …the second thread was still uploaded, and the key stays for the next page load.
    expect(requests.some((r) => r.path.includes(T2))).toBe(true);
    expect(sessionStorage.getItem(KEY)).not.toBeNull();

    down = false;
    requests.length = 0;
    await uploadLegacyThreads(client);
    expect(requests.filter((r) => r.path.includes(T1)).map((r) => r.method)).toEqual(["PUT", "POST", "POST"]);
    expect(sessionStorage.getItem(KEY)).toBeNull();
  });

  it("skips a thread Core answers 404 for (deleted, or not this member's) instead of retrying forever", async () => {
    store([thread(T1, twoMessages), thread(T2, [{ id: `u_${U2}`, role: "user", content: "Second", createdAt: 3 }])]);
    const { client, requests } = fakeCore((req) => (req.path === `/api/v1/conversations/${T1}` && req.method === "PUT" ? 404 : 200));

    await uploadLegacyThreads(client);

    expect(requests.filter((r) => r.path.includes(T1)).map((r) => r.method)).toEqual(["PUT"]);
    expect(requests.some((r) => r.path.includes(T2))).toBe(true);
    expect(sessionStorage.getItem(KEY)).toBeNull();
  });

  it("shares one run between concurrent calls (single-flight per page load)", async () => {
    store([thread(T1, twoMessages)]);
    const { client, requests } = fakeCore();

    await Promise.all([uploadLegacyThreads(client), uploadLegacyThreads(client)]);

    expect(requests.filter((r) => r.method === "PUT")).toHaveLength(1);
    expect(requests.filter((r) => r.method === "POST")).toHaveLength(2);
  });

  it("gives a message with no id in it a fresh UUID Core will accept", async () => {
    store([thread(T1, [{ id: "legacy-1", role: "user", content: "Old one", createdAt: 1 }])]);
    const { client, requests } = fakeCore();
    await uploadLegacyThreads(client);
    expect(String(requests[1]!.body!.message_id)).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });
});
