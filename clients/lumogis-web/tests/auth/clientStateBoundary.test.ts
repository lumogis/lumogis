// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-886 — client-state boundary: sign-out wipe, sign-in reconcile, push teardown,
// cross-tab decision. Real fake-indexeddb for drafts and the outbox; only the browser
// push objects are stubbed.

import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";
import {
  __resetClientStateBoundaryForTests,
  forgetPushRestore,
  holdsCopiedSignIn,
  isCrossTabSignOut,
  isSessionOver,
  LAST_SIGNED_IN_USER_KEY,
  markOwnSignIn,
  OWN_SIGN_IN_KEY,
  pingSignedOut,
  reconcileSignedInMember,
  sessionScopedQueryClient,
  SIGNED_OUT_PING_KEY,
  TAB_OWNER_KEY,
  PUSH_RESTORE_KEY,
  restorePushForMember,
  teardownPushForLogout,
  wipeMemberClientState,
} from "../../src/auth/clientStateBoundary";
import { INVITE_ONBOARDING_STORAGE_KEY } from "../../src/api/invites";
import { listDeviceNotes, putDeviceNote, syncDeviceNotes, type RowIdentity } from "../../src/pwa/captureOutbox";
import { getDraft, makeCaptureDraftKey, makeChatDraftKey, setDraft } from "../../src/pwa/drafts";
import { getLastOpenConversationId, setLastOpenConversationId } from "../../src/features/chat/useConversations";
import { clear as clearIdb, get as getIdb, keys as idbKeys } from "idb-keyval";
import { createFakeCaptureServer } from "../pwa/fakeCaptureServer";
import { jsonResponse } from "../helpers/jsonResponse";
import { restorePlatform, stubPlatform } from "../helpers/platformStub";
import { allowNotifications, installServiceWorker, removeServiceWorker } from "../helpers/serviceWorkerStub";

const ME = ["auth", "me"] as const;
const THREADS_KEY = "lumogis-chat-threads";

function newQc(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

beforeEach(async () => {
  await clearIdb();
});

afterEach(() => {
  removeServiceWorker();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("wipeMemberClientState", () => {
  it("removes threads, all lumogis:draft:* keys, the query-cache slot and the email hint", async () => {
    sessionStorage.setItem(THREADS_KEY, "{}");
    await setDraft(makeChatDraftKey("t1"), "chat");
    await setDraft(makeCaptureDraftKey("__quickcapture__"), "capture");
    localStorage.setItem("lumogis:query-cache", "{}");
    localStorage.setItem("lumogis:email:activated", "1");

    const r = await wipeMemberClientState(newQc());

    expect(r.complete).toBe(true);
    expect(sessionStorage.getItem(THREADS_KEY)).toBeNull();
    expect(await getDraft(makeChatDraftKey("t1"))).toBeUndefined();
    expect(await getDraft(makeCaptureDraftKey("__quickcapture__"))).toBeUndefined();
    expect(localStorage.getItem("lumogis:query-cache")).toBeNull();
    expect(localStorage.getItem("lumogis:email:activated")).toBeNull();
  });

  it("LUM-1038: removes the hide-until marker of the weekly online line", async () => {
    localStorage.setItem("lumogis:online-week-seen", "2099-01-01T00:00:00.000Z");
    const r = await wipeMemberClientState(newQc());
    expect(r.complete).toBe(true);
    expect(localStorage.getItem("lumogis:online-week-seen")).toBeNull();
  });

  it("LUM-994: forgets the open chat id on a sign-out wipe and on a member-switch (keep-mode) wipe", async () => {
    // The id lives in memory so Chat reopens the chat; the next member must never be sent into it.
    setLastOpenConversationId("11111111-1111-4111-8111-111111111111");
    await wipeMemberClientState(newQc());
    expect(getLastOpenConversationId()).toBeNull();

    setLastOpenConversationId("22222222-2222-4222-8222-222222222222");
    await wipeMemberClientState(newQc(), { keepQueryKey: ME });
    expect(getLastOpenConversationId()).toBeNull();
  });

  it("B1 keeps rows with unsent content, removes clean rows, keeps the login flash and device keys", async () => {
    const identity: RowIdentity = { origin: "new", base: null, sessionId: "s" };
    await putDeviceNote("pending-row", "a", { text: "unsynced" }, identity);
    // a row the server has acknowledged is clean
    await putDeviceNote("clean-row", "a", { text: "already on the server" }, identity);
    const server = createFakeCaptureServer();
    const tokens = new AccessTokenStore();
    tokens.set("tok");
    const apiClient = new ApiClient({ tokens, fetchImpl: server.fetch });
    apiClient.setSessionUserId("a");
    await syncDeviceNotes(apiClient, "a", { onlyIds: ["clean-row"] });
    expect(await getIdb("lumogis:capture-notes:meta:clean-row")).toBeDefined();
    sessionStorage.setItem("lumogis_login_flash", "Password changed");
    localStorage.setItem("lumogis-theme", "dark");
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "a");

    await wipeMemberClientState(newQc());

    expect((await listDeviceNotes("a")).map((r) => r.local_capture_id)).toEqual(["pending-row"]);
    expect(await getIdb("lumogis:capture-notes:meta:clean-row")).toBeUndefined();
    const values = JSON.stringify(await Promise.all((await idbKeys()).map((k) => getIdb(k))));
    expect(values).not.toContain("already on the server");
    expect(sessionStorage.getItem("lumogis_login_flash")).toBe("Password changed");
    expect(localStorage.getItem("lumogis-theme")).toBe("dark");
    expect(localStorage.getItem(LAST_SIGNED_IN_USER_KEY)).toBe("a");
  });

  it("clears every query by default", async () => {
    const qc = newQc();
    qc.setQueryData(["signals", "x"], 1);
    qc.setQueryData(ME, { id: "a" });
    await wipeMemberClientState(qc);
    expect(qc.getQueryCache().getAll()).toHaveLength(0);
  });

  it("with keepQueryKey keeps only ['auth','me'] and empties the mutation cache", async () => {
    const qc = newQc();
    qc.setQueryData(["signals", "x"], 1);
    qc.setQueryData(ME, { id: "a" });
    await wipeMemberClientState(qc, { keepQueryKey: ME });
    expect(qc.getQueryCache().getAll().map((q) => q.queryKey)).toEqual([ME]);
    expect(qc.getMutationCache().getAll()).toHaveLength(0);
  });

  it("is single-flight per mode", async () => {
    const qc = newQc();
    const p1 = wipeMemberClientState(qc);
    const p2 = wipeMemberClientState(qc);
    expect(p2).toBe(p1);
    await p1;
  });

  it("a full wipe requested during a keep-wipe still clears ['auth','me']", async () => {
    const qc = newQc();
    const k = wipeMemberClientState(qc, { keepQueryKey: ME });
    qc.setQueryData(ME, { id: "b" });
    const f = wipeMemberClientState(qc);
    expect(f).not.toBe(k);
    await f;
    expect(qc.getQueryData(ME)).toBeUndefined();
  });

  it("a keep-wipe requested during a full wipe runs after it, not instead of it", async () => {
    const qc = newQc();
    const order: string[] = [];
    const realClear = qc.clear.bind(qc);
    const realRemove = qc.removeQueries.bind(qc);
    vi.spyOn(qc, "clear").mockImplementation(() => {
      order.push("clear");
      realClear();
    });
    vi.spyOn(qc, "removeQueries").mockImplementation(((...a: Parameters<typeof qc.removeQueries>) => {
      order.push("removeQueries");
      return realRemove(...a);
    }) as typeof qc.removeQueries);

    const f = wipeMemberClientState(qc);
    const k = wipeMemberClientState(qc, { keepQueryKey: ME });
    expect(k).not.toBe(f);
    await k;
    expect(order).toEqual(["clear", "removeQueries"]);
  });

  it("continues when a step throws, resolves complete:false and warns with the step name only", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    sessionStorage.setItem(THREADS_KEY, "{}");
    await setDraft(makeChatDraftKey("t1"), "chat");
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new Error("denied");
    });

    const r = await wipeMemberClientState(newQc());

    expect(r.complete).toBe(false);
    expect(await getDraft(makeChatDraftKey("t1"))).toBeUndefined();
    expect(warn).toHaveBeenCalledWith("lumogis: client-state wipe step failed", "threads");
    for (const call of warn.mock.calls) {
      expect(call).toHaveLength(2);
      expect(String(call[1])).not.toMatch(/lumogis[:-]|u-/);
    }
  });

  it("the full wipe removes the invite onboarding hint; the keep-mode wipe leaves it", async () => {
    sessionStorage.setItem(INVITE_ONBOARDING_STORAGE_KEY, "{}");
    await wipeMemberClientState(newQc(), { keepQueryKey: ME });
    expect(sessionStorage.getItem(INVITE_ONBOARDING_STORAGE_KEY)).toBe("{}");
    await wipeMemberClientState(newQc());
    expect(sessionStorage.getItem(INVITE_ONBOARDING_STORAGE_KEY)).toBeNull();
  });
});

describe("reconcileSignedInMember", () => {
  const opts = (over: Partial<Parameters<typeof reconcileSignedInMember>[1]> = {}) => ({
    queryClient: newQc(),
    previousUserIdInTab: null,
    keepQueryKey: ME,
    browserTimeoutMs: 50,
    ...over,
  });

  it("with no marker wipes, unsubscribes and writes the marker and tab owner without any request", async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    const push = installServiceWorker();
    sessionStorage.setItem(THREADS_KEY, "{}");

    const r = await reconcileSignedInMember("u-b", opts());

    expect(r).toEqual({ wiped: true, complete: true });
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem(LAST_SIGNED_IN_USER_KEY)).toBe("u-b");
    expect(sessionStorage.getItem(TAB_OWNER_KEY)).toBe("u-b");
    expect(sessionStorage.getItem(THREADS_KEY)).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it("an incomplete wipe writes neither the marker nor the tab owner, and the next reconcile wipes again", async () => {
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-a");
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const drafts = await import("../../src/pwa/drafts");
    const spy = vi.spyOn(drafts, "clearAllDrafts").mockResolvedValue(false);

    const r = await reconcileSignedInMember("u-b", opts());
    expect(r).toEqual({ wiped: true, complete: false });
    expect(localStorage.getItem(LAST_SIGNED_IN_USER_KEY)).toBe("u-a");
    expect(sessionStorage.getItem(TAB_OWNER_KEY)).toBeNull();

    spy.mockRestore();
    const again = await reconcileSignedInMember("u-b", opts());
    expect(again.wiped).toBe(true);
    expect(localStorage.getItem(LAST_SIGNED_IN_USER_KEY)).toBe("u-b");
  });

  it("with a matching marker and no previous tab user does nothing", async () => {
    const push = installServiceWorker();
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-a");
    sessionStorage.setItem(TAB_OWNER_KEY, "u-a");
    sessionStorage.setItem(THREADS_KEY, "{}");
    await setDraft(makeChatDraftKey("t"), "keep");

    const r = await reconcileSignedInMember("u-a", opts());

    expect(r.wiped).toBe(false);
    expect(push.unsubscribe).not.toHaveBeenCalled();
    expect(await getDraft(makeChatDraftKey("t"))).toBe("keep");
    expect(sessionStorage.getItem(THREADS_KEY)).toBe("{}");
  });

  it("LUM-994: a member switch on this device forgets the previous member's open chat", async () => {
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-a");
    setLastOpenConversationId("33333333-3333-4333-8333-333333333333");

    const r = await reconcileSignedInMember("u-b", opts());

    expect(r.wiped).toBe(true);
    expect(getLastOpenConversationId()).toBeNull();
  });

  it("with a different marker wipes and unsubscribes", async () => {
    const push = installServiceWorker();
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-a");
    await setDraft(makeChatDraftKey("t"), "a's draft");

    const r = await reconcileSignedInMember("u-b", opts());

    expect(r.wiped).toBe(true);
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
    expect(await getDraft(makeChatDraftKey("t"))).toBeUndefined();
  });

  it("wipes when this tab's previous user differs even if the marker matches (D6)", async () => {
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-b");
    sessionStorage.setItem(TAB_OWNER_KEY, "u-b");
    const r = await reconcileSignedInMember("u-b", opts({ previousUserIdInTab: "u-a" }));
    expect(r.wiped).toBe(true);
  });

  it("wipes when the tab owner tag differs, after a reload (D12)", async () => {
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-b");
    sessionStorage.setItem(TAB_OWNER_KEY, "u-a");
    sessionStorage.setItem(THREADS_KEY, "{\"a\":1}");

    const r = await reconcileSignedInMember("u-b", opts({ previousUserIdInTab: null }));

    expect(r.wiped).toBe(true);
    expect(sessionStorage.getItem(THREADS_KEY)).toBeNull();
    expect(sessionStorage.getItem(TAB_OWNER_KEY)).toBe("u-b");
  });

  it("an unreadable marker falls back to the tab owner", async () => {
    const getItem = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, key: string) {
      if (key === LAST_SIGNED_IN_USER_KEY) throw new Error("denied");
      return null;
    });
    sessionStorage.setItem(TAB_OWNER_KEY, "u-a");
    // The mock above returns null for every other key too; read the tab owner explicitly.
    getItem.mockImplementation(function (this: Storage, key: string) {
      if (key === LAST_SIGNED_IN_USER_KEY) throw new Error("denied");
      return Object.getPrototypeOf(this) === Storage.prototype && key === TAB_OWNER_KEY ? "u-a" : null;
    });
    expect((await reconcileSignedInMember("u-a", opts())).wiped).toBe(false);

    getItem.mockImplementation(function (this: Storage, key: string) {
      if (key === LAST_SIGNED_IN_USER_KEY) throw new Error("denied");
      return null;
    });
    expect((await reconcileSignedInMember("u-a", opts())).wiped).toBe(true);
  });

  it("a matching marker and tab owner do nothing and keep threads", async () => {
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-a");
    sessionStorage.setItem(TAB_OWNER_KEY, "u-a");
    sessionStorage.setItem(THREADS_KEY, "{}");
    const r = await reconcileSignedInMember("u-a", opts());
    expect(r.wiped).toBe(false);
    expect(sessionStorage.getItem(THREADS_KEY)).toBe("{}");
  });

  it("the marker and tab owner hold the user id only; no other key appears", async () => {
    const before = [Object.keys(localStorage), Object.keys(sessionStorage)];
    await reconcileSignedInMember("u-b", opts());
    expect(localStorage.getItem(LAST_SIGNED_IN_USER_KEY)).toBe("u-b");
    expect(sessionStorage.getItem(TAB_OWNER_KEY)).toBe("u-b");
    expect(Object.keys(localStorage).filter((k) => !before[0]!.includes(k))).toEqual([LAST_SIGNED_IN_USER_KEY]);
    expect(Object.keys(sessionStorage).filter((k) => !before[1]!.includes(k))).toEqual([TAB_OWNER_KEY]);
  });

  it("a mismatch closes shown notifications", async () => {
    const push = installServiceWorker();
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-a");
    await reconcileSignedInMember("u-b", opts());
    for (const n of push.notifications) expect(n.close).toHaveBeenCalledTimes(1);
  });

  it("times out a never-resolving getRegistration and still finishes", async () => {
    installServiceWorker({ getRegistration: () => new Promise(() => {}) });
    const r = await reconcileSignedInMember("u-b", opts({ browserTimeoutMs: 20 }));
    expect(r.wiped).toBe(true);
    expect(localStorage.getItem(LAST_SIGNED_IN_USER_KEY)).toBe("u-b");
  });
});

describe("teardownPushForLogout", () => {
  interface Call {
    path: string;
    method: string;
    signal?: AbortSignal | null;
    token: string | null;
  }

  function setup(handler: (call: Call) => Response | Promise<Response>, sessionUser: string | null = "u-a") {
    const tokens = new AccessTokenStore();
    tokens.set("tok-a");
    const calls: Call[] = [];
    const onAuthExpired = vi.fn();
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const call: Call = {
        path: new URL(String(input), "http://x").pathname,
        method: init?.method ?? "GET",
        signal: init?.signal,
        token: tokens.get(),
      };
      calls.push(call);
      return handler(call);
    }) as typeof fetch;
    const client = new ApiClient({ tokens, fetchImpl, onAuthExpired });
    client.setSessionUserId(sessionUser);
    return { client, calls, onAuthExpired, tokens };
  }

  const ROW = { id: 7, notify_on_signals: true, notify_on_shared_scope: false };
  const saved = (): unknown => JSON.parse(localStorage.getItem(PUSH_RESTORE_KEY) ?? "null");

  it("sends DELETE by endpoint, then unsubscribes, and keeps the member's choices", async () => {
    const push = installServiceWorker();
    const order: string[] = [];
    push.unsubscribe.mockImplementation(async () => {
      order.push("unsubscribe");
      return true;
    });
    const { client } = setup((c) => {
      order.push(`${c.method} ${c.path}`);
      return jsonResponse(200, ROW);
    });
    await teardownPushForLogout(client);
    expect(order).toEqual(["DELETE /api/v1/notifications/subscriptions", "unsubscribe"]);
    expect(saved()).toEqual({ "u-a": { notify_on_signals: true, notify_on_shared_scope: false } });
  });

  it("remembers nothing when the member had already removed this browser in Settings (404)", async () => {
    const push = installServiceWorker();
    const { client } = setup(() => jsonResponse(404, {}));
    await teardownPushForLogout(client);
    expect(saved()).toBeNull();
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("on a 401 refreshes once through tryRefresh and never fires onAuthExpired", async () => {
    // (a) refresh fails
    let push = installServiceWorker();
    let ctx = setup((c) => (c.path.endsWith("/auth/refresh") ? jsonResponse(401, {}) : jsonResponse(401, {})));
    await teardownPushForLogout(ctx.client);
    expect(ctx.calls.filter((c) => c.path === "/api/v1/auth/refresh")).toHaveLength(1);
    expect(ctx.calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
    expect(ctx.onAuthExpired).not.toHaveBeenCalled();
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);

    // (b) refresh succeeds as the same member
    push = installServiceWorker();
    let deletes = 0;
    ctx = setup((c) => {
      if (c.path === "/api/v1/auth/refresh") return jsonResponse(200, { access_token: "tok-2", user: { id: "u-a" } });
      deletes += 1;
      return deletes === 1 ? jsonResponse(401, {}) : jsonResponse(200, ROW);
    });
    await teardownPushForLogout(ctx.client);
    expect(ctx.calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      "DELETE /api/v1/notifications/subscriptions",
      "POST /api/v1/auth/refresh",
      "DELETE /api/v1/notifications/subscriptions",
    ]);
    expect(saved()).toHaveProperty("u-a");
    localStorage.removeItem(PUSH_RESTORE_KEY);
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);

    // (c) refresh succeeds as a DIFFERENT member: no second DELETE, nothing remembered, token never stored
    push = installServiceWorker();
    const seen: Array<string | null> = [];
    ctx = setup((c) => {
      if (c.path === "/api/v1/auth/refresh") return jsonResponse(200, { access_token: "tok-b", user: { id: "u-b" } });
      return jsonResponse(401, {});
    });
    ctx.tokens.subscribe(() => seen.push(ctx.tokens.get()));
    await teardownPushForLogout(ctx.client);
    expect(ctx.calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
    expect(saved()).toBeNull();
    expect(seen).not.toContain("tok-b");
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("a 503 remembers nothing and still unsubscribes", async () => {
    const push = installServiceWorker();
    const { client } = setup(() => jsonResponse(503, {}));
    await teardownPushForLogout(client);
    expect(saved()).toBeNull();
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("survives a hanging server: aborts the request and still unsubscribes", async () => {
    const push = installServiceWorker();
    let signal: AbortSignal | null | undefined;
    const { client } = setup(
      (c) =>
        new Promise<Response>((_resolve, reject) => {
          signal = c.signal;
          c.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    );
    await teardownPushForLogout(client, { serverTimeoutMs: 30, browserTimeoutMs: 50 });
    expect(signal?.aborted).toBe(true);
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
  });

  it("makes no request when there is no subscription", async () => {
    installServiceWorker({ withSubscription: false });
    const { client, calls } = setup(() => jsonResponse(200, {}));
    await teardownPushForLogout(client);
    expect(calls).toHaveLength(0);
  });

  it("is a no-op without navigator.serviceWorker (insecure LAN HTTP)", async () => {
    const { client, calls } = setup(() => jsonResponse(200, {}));
    await expect(teardownPushForLogout(client)).resolves.toBeUndefined();
    expect(calls).toHaveLength(0);
  });

  it("closes shown notifications", async () => {
    const push = installServiceWorker();
    const { client } = setup(() => jsonResponse(200, ROW));
    await teardownPushForLogout(client);
    for (const n of push.notifications) expect(n.close).toHaveBeenCalledTimes(1);
  });

  it("still unsubscribes when getNotifications-adjacent steps hang", async () => {
    const push = installServiceWorker();
    const { client } = setup(() => jsonResponse(500, {}));
    await teardownPushForLogout(client, { browserTimeoutMs: 30 });
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
  });
});

describe("restorePushForMember (LUM-933)", () => {
  const CHOICES = { notify_on_signals: true, notify_on_shared_scope: false };

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function setup(onSubscribe: (client: ApiClient) => Response = () => jsonResponse(201, { id: 1, already_existed: false })) {
    localStorage.setItem(PUSH_RESTORE_KEY, JSON.stringify({ "u-a": CHOICES }));
    const tokens = new AccessTokenStore();
    tokens.set("tok");
    const bodies: unknown[] = [];
    const paths: string[] = [];
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), "http://x").pathname;
      paths.push(path);
      if (path.endsWith("/vapid-public-key")) return jsonResponse(200, { public_key: "AQI" });
      bodies.push(JSON.parse(String(init?.body)));
      return onSubscribe(client);
    }) as typeof fetch;
    const client: ApiClient = new ApiClient({ tokens, fetchImpl });
    client.setSessionUserId("u-a");
    return { client, bodies, paths };
  }

  it("subscribes again with the member's own choices and forgets the entry", async () => {
    const push = installServiceWorker();
    allowNotifications();
    const { client, bodies } = setup();
    expect(await restorePushForMember(client, "u-a")).toBe(true);
    expect(bodies).toEqual([
      expect.objectContaining({ endpoint: "https://push.example/e1", keys: { p256dh: "pk", auth: "ak" }, ...CHOICES }),
    ]);
    expect(localStorage.getItem(PUSH_RESTORE_KEY)).toBeNull();
    expect(push.unsubscribe).not.toHaveBeenCalled();
  });

  it("a different member inherits nothing, and the first member's entry stays", async () => {
    const push = installServiceWorker();
    allowNotifications();
    const { client, paths } = setup();
    client.setSessionUserId("u-b");
    expect(await restorePushForMember(client, "u-b")).toBe(false);
    expect(paths).toEqual([]);
    expect(push.subscribe).not.toHaveBeenCalled();
    expect(localStorage.getItem(PUSH_RESTORE_KEY)).toContain("u-a");
  });

  it.each(["default", "denied"] as const)("does nothing, and never asks, while permission is %s", async (permission) => {
    const push = installServiceWorker();
    allowNotifications(permission);
    const { client, paths } = setup();
    expect(await restorePushForMember(client, "u-a")).toBe(false);
    expect(paths).toEqual([]);
    expect(push.subscribe).not.toHaveBeenCalled();
  });

  it("keeps the entry when the server refuses, so the next load tries again", async () => {
    installServiceWorker();
    allowNotifications();
    const { client } = setup(() => jsonResponse(503, {}));
    expect(await restorePushForMember(client, "u-a")).toBe(false);
    expect(localStorage.getItem(PUSH_RESTORE_KEY)).toContain("u-a");
  });

  it("unsubscribes the browser when the member signs out while it runs", async () => {
    const push = installServiceWorker();
    allowNotifications();
    const { client } = setup((c) => {
      c.setSessionUserId(null);
      return jsonResponse(201, { id: 1, already_existed: false });
    });
    expect(await restorePushForMember(client, "u-a")).toBe(false);
    expect(push.unsubscribe).toHaveBeenCalledTimes(1);
  });
});

describe("a restore that is still running (LUM-933)", () => {
  const CHOICES = { notify_on_signals: true, notify_on_shared_scope: false };

  afterEach(() => {
    __resetClientStateBoundaryForTests();
    vi.unstubAllGlobals();
  });

  /** A's restore, held at `stage` until released (a fetch also ends when it is aborted). */
  function heldRestore(stage: "vapid" | "worker" | "post") {
    const push = installServiceWorker();
    allowNotifications();
    localStorage.setItem(PUSH_RESTORE_KEY, JSON.stringify({ "u-a": CHOICES }));
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const reached = { [stage]: false } as Record<string, boolean>;
    const hold = async (signal?: AbortSignal | null): Promise<void> => {
      reached[stage] = true;
      await Promise.race([
        gate,
        new Promise<never>((_resolve, reject) => {
          signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
      ]);
    };
    if (stage === "worker") {
      push.subscribe.mockImplementationOnce(async () => {
        await hold();
        return push.sub;
      });
    }
    const posts: string[] = [];
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), "http://x").pathname;
      if (path.endsWith("/vapid-public-key")) {
        if (stage === "vapid") await hold();
        return jsonResponse(200, { public_key: "AQI" });
      }
      posts.push(path);
      if (stage === "post") await hold(init?.signal);
      return jsonResponse(201, { id: 1, already_existed: false });
    }) as typeof fetch;
    const client = new ApiClient({ tokens: new AccessTokenStore(), fetchImpl });
    client.setSessionUserId("u-a");
    const done = restorePushForMember(client, "u-a");
    return { push, client, posts, done, release, atStage: () => vi.waitFor(() => expect(reached[stage]).toBe(true)) };
  }

  const signInB = (client: ApiClient) => {
    client.setSessionUserId(null);
    return reconcileSignedInMember("u-b", {
      queryClient: new QueryClient(),
      previousUserIdInTab: "u-a",
      keepQueryKey: ["auth", "me"],
      browserTimeoutMs: 50,
    }).then(() => client.setSessionUserId("u-b"));
  };

  it("cleans up before the next member's sign-in finishes, never after", async () => {
    const r = heldRestore("post");
    await r.atStage();
    await signInB(r.client);
    expect(r.push.unsubscribe).toHaveBeenCalled(); // A's row may exist: the browser dropped it
    r.push.unsubscribe.mockClear(); // from here on the subscription is B's
    r.release();
    expect(await r.done).toBe(false);
    expect(r.push.unsubscribe).not.toHaveBeenCalled();
  });

  it.each(["vapid", "worker"] as const)(
    "one stuck at the %s step past the bound leaves the next member's subscription alone",
    async (stage) => {
      const r = heldRestore(stage);
      await r.atStage();
      await signInB(r.client);
      r.push.unsubscribe.mockClear();
      r.release();
      expect(await r.done).toBe(false);
      expect(r.posts).toEqual([]);
      expect(r.push.unsubscribe).not.toHaveBeenCalled();
    },
  );

  it("sends nothing once the member changed notifications by hand", async () => {
    const r = heldRestore("vapid");
    await r.atStage();
    const forgotten = forgetPushRestore(r.client);
    expect(localStorage.getItem(PUSH_RESTORE_KEY)).toBeNull();
    r.release();
    await forgotten;
    expect(await r.done).toBe(false);
    expect(r.posts).toEqual([]);
  });

  it("forgetPushRestore drops only the signed-in member's entry", async () => {
    localStorage.setItem(PUSH_RESTORE_KEY, JSON.stringify({ "u-a": CHOICES, "u-b": CHOICES }));
    const client = new ApiClient({ tokens: new AccessTokenStore() });
    client.setSessionUserId("u-a");
    await forgetPushRestore(client);
    expect(JSON.parse(localStorage.getItem(PUSH_RESTORE_KEY)!)).toEqual({ "u-b": CHOICES });
  });
});

describe("isSessionOver (LUM-933)", () => {
  const at = { marker: "u-a", tabOwner: "u-a", ping: "p1" };

  it.each([
    ["nothing changed", at, at, false],
    ["another member signed in", at, { ...at, marker: "u-b" }, true],
    ["this tab was used by another member", at, { ...at, tabOwner: "u-b" }, true],
    ["someone pressed Sign out", at, { ...at, ping: "p2" }, true],
    ["the first Sign out on this device", { ...at, ping: null }, at, true],
    ["the marker was cleared", at, { ...at, marker: null }, false],
    ["an incomplete wipe left the previous member's marker", { ...at, marker: "u-b" }, { ...at, marker: "u-b" }, false],
    ["storage was unreadable at sign-in", null, at, false],
    ["storage is unreadable now", at, null, false],
  ])("%s", (_name, then, now, over) => {
    expect(isSessionOver("u-a", then, now)).toBe(over);
  });
});

describe("cross-tab signals (D13)", () => {
  it("isCrossTabSignOut truth table", () => {
    expect(isCrossTabSignOut({ key: SIGNED_OUT_PING_KEY, newValue: "n" }, "u-a")).toBe(true);
    expect(isCrossTabSignOut({ key: LAST_SIGNED_IN_USER_KEY, newValue: "u-b" }, "u-a")).toBe(true);
    expect(isCrossTabSignOut({ key: LAST_SIGNED_IN_USER_KEY, newValue: "u-a" }, "u-a")).toBe(false);
    expect(isCrossTabSignOut({ key: LAST_SIGNED_IN_USER_KEY, newValue: null }, "u-a")).toBe(false);
    expect(isCrossTabSignOut({ key: null, newValue: null }, "u-a")).toBe(false);
    expect(isCrossTabSignOut({ key: SIGNED_OUT_PING_KEY, newValue: "n" }, null)).toBe(false);
    expect(isCrossTabSignOut({ key: LAST_SIGNED_IN_USER_KEY, newValue: "u-b" }, null)).toBe(false);
    expect(isCrossTabSignOut({ key: "unrelated", newValue: "x" }, "u-a")).toBe(false);
  });

  it("pingSignedOut writes a different value on each call and no user data", () => {
    const values: string[] = [];
    const set = vi.spyOn(Storage.prototype, "setItem").mockImplementation((k: string, v: string) => {
      if (k === SIGNED_OUT_PING_KEY) values.push(v);
    });
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u-secret-id");
    pingSignedOut();
    pingSignedOut();
    set.mockRestore();
    expect(values).toHaveLength(2);
    expect(values[0]).not.toBe(values[1]);
    for (const v of values) expect(v).not.toContain("u-secret-id");
  });
});

describe("sessionScopedQueryClient (LUM-897)", () => {
  it("reads and writes through until a wipe, then drops data writes; a new handle writes again", async () => {
    const qc = new QueryClient();
    const a = sessionScopedQueryClient(qc);
    expect(a).toBeInstanceOf(QueryClient);
    a.setQueryData(["k"], "a1");
    expect(qc.getQueryData(["k"])).toBe("a1");
    expect(a.getQueryData(["k"])).toBe("a1");
    expect(a.getQueryCache()).toBe(qc.getQueryCache());
    expect(a.setQueryData).toBe(a.setQueryData);

    await wipeMemberClientState(qc);
    expect(a.setQueryData(["k"], "a2")).toBeUndefined();
    expect(a.setQueriesData({ queryKey: ["k"] }, "a3")).toEqual([]);
    expect(qc.getQueryData(["k"])).toBeUndefined();

    const b = sessionScopedQueryClient(qc);
    b.setQueryData(["k"], "b1");
    a.setQueryData(["k"], "a4");
    expect(qc.getQueryData(["k"])).toBe("b1");
    expect(b.setQueriesData({ queryKey: ["k"] }, "b2")).toEqual([[["k"], "b2"]]);
  });

  it("the epoch ends when the wipe is called, before its query step runs", () => {
    const qc = new QueryClient();
    const a = sessionScopedQueryClient(qc);
    void wipeMemberClientState(qc, { keepQueryKey: ["auth", "me"] });
    a.setQueryData(["late"], "a");
    expect(qc.getQueryData(["late"])).toBeUndefined();
  });

  it("a wipe of one client leaves another client's handles live", async () => {
    const one = new QueryClient();
    const two = sessionScopedQueryClient(new QueryClient());
    await wipeMemberClientState(one);
    two.setQueryData(["k"], "v");
    expect(two.getQueryData(["k"])).toBe("v");
  });
});

describe("the iPhone Home Screen app's own sign-in (LUM-1215)", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => restorePlatform());

  it("holds a copied sign-in until one was made in the app", () => {
    stubPlatform("iphone", { standalone: true });
    expect(holdsCopiedSignIn()).toBe(true);
    // The browser tab writes this one too, so it says nothing about where the sign-in was made.
    localStorage.setItem(LAST_SIGNED_IN_USER_KEY, "u1");
    expect(holdsCopiedSignIn()).toBe(true);
    markOwnSignIn();
    expect(localStorage.getItem(OWN_SIGN_IN_KEY)).toBe("1");
    expect(holdsCopiedSignIn()).toBe(false);
  });

  it.each([
    ["iphone", false],
    ["android", true],
    ["desktop", true],
    ["android", false],
  ] as const)("does nothing on %s (installed: %s)", (device, standalone) => {
    stubPlatform(device, { standalone });
    expect(holdsCopiedSignIn()).toBe(false);
    markOwnSignIn();
    expect(localStorage.getItem(OWN_SIGN_IN_KEY)).toBeNull();
  });

  it("keeps the mark at sign-out", async () => {
    localStorage.setItem(OWN_SIGN_IN_KEY, "1");
    await wipeMemberClientState(newQc());
    expect(localStorage.getItem(OWN_SIGN_IN_KEY)).toBe("1");
  });

  it("leaves things as before when storage cannot be read or written", () => {
    stubPlatform("iphone", { standalone: true });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    expect(holdsCopiedSignIn()).toBe(false);
    expect(() => markOwnSignIn()).not.toThrow();
  });
});
