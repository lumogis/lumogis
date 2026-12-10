// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the auto-sync hook (LUM-977 step 2b, U1–U11). Timers are faked without `setImmediate`
// (fake-indexeddb schedules on it); `syncDeviceNotes` is wrapped so a case can hold or fail a run.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render } from "@testing-library/react";
import { del, delMany, keys, set } from "idb-keyval";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";
import { NOTES_LIST_KEY, noteDetailKey } from "../../src/features/capture/useNotesList";
import * as outbox from "../../src/pwa/captureOutbox";
import { requestCaptureSync, useCaptureOutboxAutoSync } from "../../src/pwa/useCaptureOutboxAutoSync";
import { createFakeCaptureServer, type FakeCaptureServer } from "./fakeCaptureServer";

const auth = vi.hoisted(() => ({
  current: { client: null as unknown, user: null as { id: string } | null, status: "authenticated" as string },
}));
vi.mock("../../src/auth/AuthProvider", () => ({ useAuth: () => auth.current }));
vi.mock("../../src/pwa/captureOutbox", async (importOriginal) => {
  const m = await importOriginal<typeof import("../../src/pwa/captureOutbox")>();
  return { ...m, syncDeviceNotes: vi.fn(m.syncDeviceNotes), hasDeviceNotesWaiting: vi.fn(m.hasDeviceNotesWaiting) };
});

class FakeChannel {
  static buses = new Map<string, Set<FakeChannel>>();
  onmessage: ((ev: MessageEvent) => void) | null = null;
  constructor(readonly name: string) {
    const bus = FakeChannel.buses.get(name) ?? new Set<FakeChannel>();
    bus.add(this);
    FakeChannel.buses.set(name, bus);
  }
  postMessage(data: unknown): void {
    for (const other of FakeChannel.buses.get(this.name) ?? []) {
      if (other !== this) queueMicrotask(() => other.onmessage?.({ data } as MessageEvent));
    }
  }
  close(): void {
    FakeChannel.buses.get(this.name)?.delete(this);
  }
}

const ID = (o: Partial<outbox.RowIdentity> = {}): outbox.RowIdentity => ({ origin: "new", base: null, sessionId: "s", ...o });
const A = "owner-a";
const B = "owner-b";

/** Let fake-indexeddb (setImmediate) and promise chains run, without moving the faked clock. */
async function settle(): Promise<void> {
  for (let i = 0; i < 60; i += 1) await new Promise<void>((r) => setImmediate(r));
}
async function advance(ms: number): Promise<void> {
  await act(async () => {
    vi.advanceTimersByTime(ms);
    await settle();
  });
}

async function rowFor(id: string): Promise<outbox.DeviceNote> {
  const t = new Date().toISOString();
  return {
    v: 2,
    local_capture_id: id,
    origin: "new",
    owner_user_id: A,
    fields: { title: "", text: "waiting", url: null, in_chat: true, pinned: false },
    base: null,
    attachments: [],
    rev: 1,
    acked_rev: 0,
    created_at: t,
    updated_at: t,
    status: "idle",
    last_error: null,
  };
}

function Harness(): null {
  useCaptureOutboxAutoSync();
  return null;
}

describe("useCaptureOutboxAutoSync (LUM-977 step 2b)", () => {
  let server: FakeCaptureServer;
  let qc: QueryClient;
  let client: ApiClient;
  const syncMock = vi.mocked(outbox.syncDeviceNotes);
  const waitingMock = vi.mocked(outbox.hasDeviceNotesWaiting);
  const realBroadcast = (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel;

  beforeAll(() => {
    (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel = FakeChannel;
  });
  afterAll(() => {
    (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel = realBroadcast;
  });

  beforeEach(async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
    outbox.__resetCaptureNotesForTests();
    outbox.resetCaptureNotesModuleState();
    FakeChannel.buses = new Map();
    const mine = (await keys()).filter((k) => typeof k === "string" && k.startsWith("lumogis:capture-notes:"));
    if (mine.length) await delMany(mine);
    Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
    server = createFakeCaptureServer();
    const tokens = new AccessTokenStore();
    tokens.set("tok");
    client = new ApiClient({ tokens, fetchImpl: server.fetch });
    client.setSessionUserId(A);
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    auth.current = { client, user: { id: A }, status: "authenticated" };
    const real = await vi.importActual<typeof import("../../src/pwa/captureOutbox")>("../../src/pwa/captureOutbox");
    syncMock.mockReset();
    syncMock.mockImplementation(real.syncDeviceNotes);
    waitingMock.mockReset();
    waitingMock.mockImplementation(real.hasDeviceNotesWaiting);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
  });

  const mount = async () => {
    const view = render(
      <QueryClientProvider client={qc}>
        <Harness />
      </QueryClientProvider>,
    );
    await advance(0);
    return view;
  };

  it("U1 mounting while online with a waiting row runs one sync", async () => {
    await outbox.putDeviceNote("n1", A, { text: "waiting" }, ID());
    await mount();
    await advance(0);
    expect(syncMock).toHaveBeenCalledTimes(1);
    expect(server.noteByClientId("n1")?.text).toBe("waiting");
  });

  it("U2 an online event runs a sync; offline nothing runs", async () => {
    await mount();
    syncMock.mockClear();
    Object.defineProperty(navigator, "onLine", { value: false, configurable: true });
    window.dispatchEvent(new Event("visibilitychange"));
    await advance(60_000);
    expect(syncMock).not.toHaveBeenCalled();
    Object.defineProperty(navigator, "onLine", { value: true, configurable: true });
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await settle();
    });
    expect(syncMock).toHaveBeenCalledTimes(1);
  });

  it("U3 two triggers during one run start no second run", async () => {
    let release!: () => void;
    const held = new Promise<void>((r) => {
      release = r;
    });
    syncMock.mockImplementation(async () => {
      await held;
      return { uploaded: 0, failed: 0, skipped: 0, stopped: false, unreachable: false, rows: {} };
    });
    await mount();
    expect(syncMock).toHaveBeenCalledTimes(1);
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      requestCaptureSync();
      document.dispatchEvent(new Event("visibilitychange"));
      await settle();
    });
    expect(syncMock).toHaveBeenCalledTimes(1);
    release();
    await advance(0);
  });

  it("U4 with nothing waiting, the 60 s tick reads the index and sends no request", async () => {
    await mount();
    syncMock.mockClear();
    server.requests.length = 0;
    await advance(60_000);
    expect(waitingMock).toHaveBeenCalled();
    expect(syncMock).not.toHaveBeenCalled();
    expect(server.requests).toHaveLength(0);
  });

  it("U5 a run that uploaded a new note invalidates the list; one that uploaded an edit writes both caches and refetches nothing", async () => {
    const invalidate = vi.spyOn(qc, "invalidateQueries");
    await outbox.putDeviceNote("n1", A, { text: "brand new" }, ID());
    await mount();
    await advance(0);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: NOTES_LIST_KEY });
    invalidate.mockClear();

    server.seed({ id: "s1", title: "T", text: "old" });
    const item = { id: "s1", title: "T", text: "old", url: null, in_chat: true, attachment_count: 0, updated_at: "2026-01-01T00:00:00Z" };
    qc.setQueryData(NOTES_LIST_KEY, { pages: [{ captures: [{ id: "other", attachment_count: 0 }, item], total: 2, limit: 30, offset: 0 }], pageParams: [0] });
    qc.setQueryData(noteDetailKey("s1"), { id: "s1", title: "T", text: "old", url: null, in_chat: true, attachments: [], transcripts: [], updated_at: "x" });
    const base = { title: "T", text: "old", url: null, in_chat: true, pinned: false };
    await outbox.putDeviceNote("edit-s1", A, { text: "edited" }, ID({ origin: "edit", serverCaptureId: "s1", base }));
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await settle();
    });
    const list = qc.getQueryData<{ pages: Array<{ captures: Array<{ id: string; text: string }> }> }>(NOTES_LIST_KEY)!;
    expect(list.pages[0]!.captures[0]).toMatchObject({ id: "s1", text: "edited" });
    expect(qc.getQueryData<{ text: string }>(noteDetailKey("s1"))?.text).toBe("edited");
    expect(invalidate).not.toHaveBeenCalledWith({ queryKey: NOTES_LIST_KEY });
  });

  it("U5b a photo a background run uploads is an edit: the cached row moves to the top (LUM-977 step 3)", async () => {
    // VERIFY-PLAN: the background run must pass `uploadedNow`, or the row stays where it was
    // while the server moved the note's edit time.
    server.seed({ id: "s2", title: "T", text: "same" });
    const item = { id: "s2", title: "T", text: "same", url: null, in_chat: true, pinned: false, attachment_count: 0, updated_at: "2026-01-01T00:00:00Z" };
    const other = { id: "other", title: "", text: "x", url: null, in_chat: true, pinned: false, attachment_count: 0, updated_at: "2026-02-01T00:00:00Z" };
    qc.setQueryData(NOTES_LIST_KEY, { pages: [{ captures: [other, item], total: 2, limit: 30, offset: 0 }], pageParams: [0] });
    const base = { title: "T", text: "same", url: null, in_chat: true, pinned: false };
    await outbox.addDeviceAttachment(
      "edit-s2",
      A,
      new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" }),
      "image",
      "image/png",
      ID({ origin: "edit", serverCaptureId: "s2", base }),
    );
    await mount();
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await settle();
    });
    const list = qc.getQueryData<{ pages: Array<{ captures: Array<{ id: string; attachment_count: number; updated_at: string }> }> }>(NOTES_LIST_KEY)!;
    expect(list.pages[0]!.captures.map((c) => c.id)).toEqual(["s2", "other"]);
    expect(list.pages[0]!.captures[0]!.attachment_count).toBe(1);
    expect(list.pages[0]!.captures[0]!.updated_at).not.toBe("2026-01-01T00:00:00Z");
  });

  it("U6 signed out: nothing runs", async () => {
    auth.current = { client, user: null, status: "anonymous" };
    await mount();
    await advance(120_000);
    expect(syncMock).not.toHaveBeenCalled();
    requestCaptureSync();
    expect(syncMock).not.toHaveBeenCalled();
  });

  it("U7 an unreachable run schedules the next at 30 s, 60 s, 120 s … capped at 15 min; online or a success resets it", async () => {
    const unreachable = { uploaded: 0, failed: 0, skipped: 0, stopped: false, unreachable: true, rows: {} };
    syncMock.mockImplementation(async () => unreachable);
    await mount();
    expect(syncMock).toHaveBeenCalledTimes(1);
    for (const wait of [30_000, 60_000, 120_000, 240_000, 480_000, 900_000, 900_000]) {
      await advance(wait - 1);
      const before = syncMock.mock.calls.length;
      await advance(1);
      expect(syncMock.mock.calls.length).toBe(before + 1);
    }
    // an online event resets: the next failure is back at 30 s
    syncMock.mockImplementation(async () => ({ ...unreachable, unreachable: false }));
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await settle();
    });
    syncMock.mockImplementation(async () => unreachable);
    syncMock.mockClear();
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await settle();
    });
    expect(syncMock).toHaveBeenCalledTimes(1);
    await advance(29_999);
    expect(syncMock).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(syncMock).toHaveBeenCalledTimes(2);
  });

  it("U8 visibilitychange to visible runs a sync", async () => {
    await mount();
    syncMock.mockClear();
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await settle();
    });
    expect(syncMock).toHaveBeenCalledTimes(1);
  });

  it("U9 after a sign-out reset, the next sign-in's trigger starts its own run (the reset step cleared the in-flight run)", async () => {
    let release!: () => void;
    const held = new Promise<void>((r) => {
      release = r;
    });
    syncMock.mockImplementationOnce(async () => {
      await held; // member A's run hangs across the sign-out
      return { uploaded: 0, failed: 0, skipped: 0, stopped: true, unreachable: false, rows: {} };
    });
    const idle = { uploaded: 0, failed: 0, skipped: 0, stopped: false, unreachable: false, rows: {} };
    const viewA = await mount();
    expect(syncMock).toHaveBeenCalledTimes(1);
    // sign-out: the boundary's reset step; then B signs in
    outbox.resetCaptureNotesModuleState();
    viewA.unmount();
    syncMock.mockImplementation(async () => idle);
    client.setSessionUserId(B);
    auth.current = { client, user: { id: B }, status: "authenticated" };
    const viewB = await mount();
    expect(syncMock).toHaveBeenCalledTimes(2);
    expect(syncMock.mock.calls[1]![1]).toBe(B);
    // B signs out, and A signs back in while A's first run is still hanging: it starts its own run
    outbox.resetCaptureNotesModuleState();
    viewB.unmount();
    client.setSessionUserId(A);
    auth.current = { client, user: { id: A }, status: "authenticated" };
    await mount();
    expect(syncMock).toHaveBeenCalledTimes(3);
    expect(syncMock.mock.calls[2]![1]).toBe(A);
    release();
    await advance(0);
  });

  it("U10 a change in this tab that leaves a pending row starts a run 2 s later; one that leaves only clean rows does not", async () => {
    await mount();
    syncMock.mockClear();
    await act(async () => {
      await outbox.putDeviceNote("n1", A, { text: "typed" }, ID());
    });
    await advance(1999);
    expect(syncMock).not.toHaveBeenCalled();
    await advance(1);
    expect(syncMock).toHaveBeenCalledTimes(1);
    await advance(0);
    expect(server.noteByClientId("n1")?.text).toBe("typed");

    // everything is clean now: a store write that leaves nothing waiting starts no run
    syncMock.mockClear();
    await act(async () => {
      expect(await outbox.removeIfClean("n1", A)).toBe(true); // a write (it emits) that leaves nothing waiting
    });
    await advance(2500);
    expect(syncMock).not.toHaveBeenCalled();
  });

  it("U11 another tab's change message starts no run; a write to a row open in this tab starts the timer but the run skips it", async () => {
    await mount();
    syncMock.mockClear();
    // a note is waiting (written without a change event, as another tab would)
    const waiting = { ...(await rowFor("n9")) };
    await set(`lumogis:capture-notes:meta:n9`, waiting);
    await set(`lumogis:capture-notes:index`, ["n9"]);
    const other = new (globalThis as unknown as { BroadcastChannel: typeof FakeChannel }).BroadcastChannel("lumogis-capture-notes");
    other.postMessage({ tab: "another-tab", localId: "n9" });
    await advance(0); // the message arrives
    await advance(5000);
    expect(syncMock).not.toHaveBeenCalled();
    await del("lumogis:capture-notes:meta:n9");
    await del("lumogis:capture-notes:index");

    const release = outbox.registerOpenRow("n1");
    await act(async () => {
      await outbox.putDeviceNote("n1", A, { text: "typing" }, ID());
    });
    await advance(2000);
    expect(syncMock).toHaveBeenCalledTimes(1);
    const result = await syncMock.mock.results[0]!.value;
    expect(result.rows.n1).toEqual({ kind: "skipped", reason: "open" });
    expect(server.requests).toHaveLength(0);
    release();
  });
});
