// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W1 — `ApiClient.uploadWithProgress`: an XMLHttpRequest upload (fetch has no
// upload progress) that keeps `fetch`'s auth rules, including the LUM-886 member-switch
// rule: a 401 is replayed only for the member who sent it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient, ApiError } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";

/** A stand-in for XMLHttpRequest the test drives by hand. */
class FakeXhr {
  static instances: FakeXhr[] = [];
  method = "";
  url = "";
  headers: Record<string, string> = {};
  withCredentials = false;
  body: unknown = null;
  status = 0;
  responseText = "";
  aborted = false;
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = {
    onprogress: null,
  };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  ontimeout: (() => void) | null = null;

  constructor() {
    FakeXhr.instances.push(this);
  }
  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string): void {
    this.headers[name] = value;
  }
  getResponseHeader(name: string): string | null {
    return name.toLowerCase() === "content-type" ? "application/json" : null;
  }
  send(body: unknown): void {
    this.body = body;
  }
  abort(): void {
    this.aborted = true;
    this.onabort?.();
  }
  /** Finish the request with a status and a JSON body. */
  respond(status: number, body: unknown): void {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
  progress(loaded: number, total: number): void {
    this.upload.onprogress?.({ lengthComputable: true, loaded, total });
  }
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const tick = (): Promise<void> => new Promise((r) => setTimeout(r, 0));

function form(): FormData {
  const fd = new FormData();
  fd.append("file", new File(["x"], "letter.txt", { type: "text/plain" }));
  return fd;
}

beforeEach(() => {
  FakeXhr.instances = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ApiClient.uploadWithProgress (LUM-1017 W1)", () => {
  it("sends the form with the bearer token and credentials, and reports progress", async () => {
    const tokens = new AccessTokenStore();
    tokens.set("tok-1");
    const client = new ApiClient({ tokens, baseUrl: "http://core" });
    const onProgress = vi.fn();

    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form(), { onProgress });
    await tick();
    const xhr = FakeXhr.instances[0]!;
    expect(xhr.method).toBe("POST");
    expect(xhr.url).toBe("http://core/api/v1/chat/attachments");
    expect(xhr.headers.Authorization).toBe("Bearer tok-1");
    expect(xhr.withCredentials).toBe(true);
    expect(xhr.body).toBeInstanceOf(FormData);
    // The browser sets the multipart boundary itself.
    expect(Object.keys(xhr.headers).map((h) => h.toLowerCase())).not.toContain("content-type");

    xhr.progress(50, 200);
    xhr.progress(200, 200);
    xhr.respond(202, { attachment_id: "a1" });
    const res = await pending;

    expect(onProgress.mock.calls).toEqual([
      [50, 200],
      [200, 200],
    ]);
    expect(res.status).toBe(202);
    expect(await res.json()).toEqual({ attachment_id: "a1" });
  });

  it("refreshes once on a 401 and sends the upload again with the new token", async () => {
    const tokens = new AccessTokenStore();
    tokens.set("old");
    const fetchImpl = vi.fn(async () => jsonResponse(200, { access_token: "new" })) as unknown as typeof fetch;
    const client = new ApiClient({ tokens, fetchImpl });

    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form());
    await tick();
    FakeXhr.instances[0]!.respond(401, { detail: "expired" });
    await tick();
    await tick();
    expect(FakeXhr.instances).toHaveLength(2);
    expect(FakeXhr.instances[1]!.headers.Authorization).toBe("Bearer new");
    FakeXhr.instances[1]!.respond(202, { attachment_id: "a1" });

    expect((await pending).status).toBe(202);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("a second 401 is returned, so the caller can raise ApiError(401)", async () => {
    const tokens = new AccessTokenStore();
    tokens.set("old");
    const fetchImpl = vi.fn(async () => jsonResponse(200, { access_token: "new" })) as unknown as typeof fetch;
    const client = new ApiClient({ tokens, fetchImpl });

    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form());
    await tick();
    FakeXhr.instances[0]!.respond(401, { detail: "expired" });
    await tick();
    await tick();
    FakeXhr.instances[1]!.respond(401, { detail: "expired" });

    const res = await pending;
    expect(res.status).toBe(401);
    expect(FakeXhr.instances).toHaveLength(2); // refreshed once, sent once more, no third
  });

  it("a refresh that fails expires the session and returns the 401", async () => {
    const tokens = new AccessTokenStore();
    tokens.set("old");
    const fetchImpl = vi.fn(async () => jsonResponse(401, { detail: "revoked" })) as unknown as typeof fetch;
    const onAuthExpired = vi.fn();
    const client = new ApiClient({ tokens, fetchImpl, onAuthExpired });

    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form());
    await tick();
    FakeXhr.instances[0]!.respond(401, { detail: "expired" });
    const res = await pending;

    expect(res.status).toBe(401);
    expect(onAuthExpired).toHaveBeenCalledTimes(1);
    expect(FakeXhr.instances).toHaveLength(1);
  });

  it("member switch (LUM-886): a 401 for member A's upload is never replayed as member B", async () => {
    const tokens = new AccessTokenStore();
    tokens.set("tok-a");
    let releaseRefresh!: () => void;
    const refreshHeld = new Promise<void>((r) => {
      releaseRefresh = r;
    });
    const fetchImpl = vi.fn(async () => {
      await refreshHeld;
      return jsonResponse(200, { access_token: "tok-b", user: { id: "u-b" } });
    }) as unknown as typeof fetch;
    const onAuthExpired = vi.fn();
    const client = new ApiClient({ tokens, fetchImpl, onAuthExpired });
    client.setSessionUserId("u-a");

    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form());
    await tick();
    FakeXhr.instances[0]!.respond(401, { detail: "expired" });
    await tick();
    // A signs out and B signs in on this client while A's refresh is in flight.
    client.setSessionUserId(null);
    tokens.set("tok-b");
    client.setSessionUserId("u-b");
    releaseRefresh();
    const res = await pending;

    expect(res.status).toBe(401);
    expect(FakeXhr.instances).toHaveLength(1); // not sent again, not as B
    expect(onAuthExpired).not.toHaveBeenCalled(); // and B's session is not expired
  });

  it("member switch before the 401 arrives returns it untouched, with no refresh", async () => {
    const tokens = new AccessTokenStore();
    tokens.set("tok-a");
    const fetchImpl = vi.fn() as unknown as typeof fetch;
    const client = new ApiClient({ tokens, fetchImpl });
    client.setSessionUserId("u-a");

    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form());
    await tick();
    client.setSessionUserId(null);
    client.setSessionUserId("u-b");
    FakeXhr.instances[0]!.respond(401, { detail: "expired" });

    expect((await pending).status).toBe(401);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("aborting rejects with an AbortError and aborts the request", async () => {
    const client = new ApiClient({ tokens: new AccessTokenStore() });
    const controller = new AbortController();

    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form(), { signal: controller.signal });
    await tick();
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(FakeXhr.instances[0]!.aborted).toBe(true);
  });

  it("an already aborted signal never sends", async () => {
    const client = new ApiClient({ tokens: new AccessTokenStore() });
    const controller = new AbortController();
    controller.abort();

    await expect(
      client.uploadWithProgress("/api/v1/chat/attachments", form(), { signal: controller.signal }),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(FakeXhr.instances).toHaveLength(0);
  });

  it("a network error is ApiError(0, 'network')", async () => {
    const client = new ApiClient({ tokens: new AccessTokenStore() });
    const pending = client.uploadWithProgress("/api/v1/chat/attachments", form());
    await tick();
    FakeXhr.instances[0]!.onerror?.();

    const err = await pending.catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 0, detail: "network" });
  });
});
