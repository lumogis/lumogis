// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the LUM-977 step 2b device notes and upload protocol: real idb-keyval on fake-indexeddb.

import { del, delMany, get, keys, set } from "idb-keyval";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "../../src/api/client";
import { AccessTokenStore } from "../../src/api/tokens";
import {
  __resetCaptureNotesForTests,
  __setCaptureNotesFaultForTests,
  __setCaptureOutboxBackendForTests,
  addDeviceAttachment,
  blobToStored,
  CAPTURE_NOTES_PREFIX,
  EMPTY_FIELDS,
  findRowForServerId,
  getDeviceAttachmentBlob,
  getDeviceNote,
  getMovedServerId,
  listDeviceNotes,
  markAttachmentRemoved,
  MAX_SINGLE_IMAGE_BYTES,
  onDeviceNotesChanged,
  purgeCleanRows,
  putDeviceNote,
  readStoredBlob,
  registerOpenRow,
  removeIfClean,
  removePendingAttachment,
  syncDeviceNotes,
  uploadTimeoutMs,
  type DeviceNote,
  type RowIdentity,
  type SyncClock,
  CaptureOutboxError,
  claimLegacyOutboxItem,
  discardOutboxItem,
  listLegacyOutboxItems,
  MAX_SINGLE_AUDIO_BYTES,
} from "../../src/pwa/captureOutbox";
import { createFakeCaptureServer, type FakeCaptureServer } from "./fakeCaptureServer";

function makeClient(tokens: AccessTokenStore, fetchImpl: typeof fetch, sessionUser: string | null = "a"): ApiClient {
  const c = new ApiClient({ tokens, fetchImpl });
  c.setSessionUserId(sessionUser);
  return c;
}

// =====================================================================================
// LUM-977 step 2b — device notes (v2) and the upload protocol (O1–O45)
// =====================================================================================
//
// Test substrate rules (D6.1, D6.4, D6.5 R3):
//  - Blobs are stored as `{v: 2, buffer, type}`, so every Blob case runs on the real store and
//    asserts the size and type of the rebuilt Blob and of the uploaded part.
//  - Time: the protocol takes `opts.clock`; tests drive it with one manual clock. Do NOT call
//    `vi.useFakeTimers()` with the default `toFake` here: it fakes `setImmediate`, which
//    `fake-indexeddb` schedules on, and every IndexedDB call stalls.
//  - `BroadcastChannel`: an in-file stub (`FakeChannel`, one shared bus per name) is installed on
//    `globalThis`; jsdom's window has none.
//  - Two tabs (O29, O35, O38): `vi.resetModules()` and two dynamic imports of `captureOutbox.ts`
//    give two module instances (two `TAB_ID`s, two registries) on the one fake-indexeddb database.

type OutboxModule = typeof import("../../src/pwa/captureOutbox");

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
      if (other === this) continue;
      queueMicrotask(() => other.onmessage?.({ data } as MessageEvent));
    }
  }
  close(): void {
    FakeChannel.buses.get(this.name)?.delete(this);
  }
}

const settle = (): Promise<void> => new Promise((r) => setTimeout(r, 15));

function makeClock(start = 1_000_000): SyncClock & {
  advance(ms: number): Promise<void>;
  set(v: number): void;
  onNow?: (n: number) => void;
} {
  let t = start;
  let seq = 0;
  let calls = 0;
  const timers = new Map<number, { at: number; fn: () => void }>();
  const clock = {
    onNow: undefined as ((n: number) => void) | undefined,
    now: () => {
      calls += 1;
      clock.onNow?.(calls);
      return t;
    },
    setTimeout: (fn: () => void, ms: number) => {
      seq += 1;
      timers.set(seq, { at: t + ms, fn });
      return seq;
    },
    clearTimeout: (h: unknown) => {
      timers.delete(h as number);
    },
    advance: async (ms: number) => {
      t += ms;
      for (const [id, tm] of Array.from(timers)) {
        if (tm.at <= t) {
          timers.delete(id);
          tm.fn();
        }
      }
      await settle();
    },
    set: (v: number) => {
      t = v;
    },
  };
  return clock;
}

const OWNER = "owner-a";
const identityNew = (sessionId = "sess-1"): RowIdentity => ({ origin: "new", base: null, sessionId });
const rowKeyOf = (id: string): string => `${CAPTURE_NOTES_PREFIX}meta:${id}`;
const png = (n = 8): Blob => new Blob([new Uint8Array(n).fill(7)], { type: "image/png" });
const webm = (n = 8): Blob => new Blob([new Uint8Array(n).fill(9)], { type: "audio/webm;codecs=opus" });

async function wipeStore(): Promise<void> {
  const all = await keys();
  const mine = all.filter(
    (k) =>
      typeof k === "string" &&
      (k.startsWith("lumogis:capture-notes:") || k.startsWith("lumogis:capture-outbox:") || k.startsWith("lumogis:draft:")),
  );
  if (mine.length) await delMany(mine);
}

async function rawRow(id: string): Promise<DeviceNote | undefined> {
  return (await get(rowKeyOf(id))) as DeviceNote | undefined;
}

async function patchRaw(id: string, fn: (r: DeviceNote) => void): Promise<void> {
  const r = (await get(rowKeyOf(id))) as DeviceNote;
  fn(r);
  await set(rowKeyOf(id), r);
}

async function blobKeysInStore(): Promise<string[]> {
  return (await keys()).filter((k): k is string => typeof k === "string" && k.startsWith(`${CAPTURE_NOTES_PREFIX}blob:`));
}

describe("device notes v2 and the upload protocol (LUM-977 step 2b)", () => {
  let server: FakeCaptureServer;
  let tokens: AccessTokenStore;
  let client: ApiClient;
  let clock: ReturnType<typeof makeClock>;
  let labels: string[];
  const realBroadcast = (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel;

  beforeAll(() => {
    (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel = FakeChannel;
  });
  afterAll(() => {
    (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel = realBroadcast;
  });

  beforeEach(async () => {
    __setCaptureOutboxBackendForTests(null);
    __resetCaptureNotesForTests();
    FakeChannel.buses = new Map();
    await wipeStore();
    server = createFakeCaptureServer();
    tokens = new AccessTokenStore();
    tokens.set("tok");
    client = makeClient(tokens, server.fetch, OWNER);
    clock = makeClock();
    labels = [];
  });

  afterEach(async () => {
    __setCaptureNotesFaultForTests(null);
    vi.restoreAllMocks();
    await settle();
  });

  const sync = (opts: { onlyIds?: string[] } = {}) => syncDeviceNotes(client, OWNER, { ...opts, clock });
  const newNote = async (id: string, patch = {}, sess = "sess-1"): Promise<void> => {
    await putDeviceNote(id, OWNER, { text: "hello", ...patch }, identityNew(sess));
  };

  it("O1 putDeviceNote on a missing row writes a v2 row under the new prefix", async () => {
    expect(await putDeviceNote("n1", OWNER, { text: "hi" }, identityNew())).toBe("ok");
    const row = (await rawRow("n1"))!;
    expect(row).toMatchObject({
      v: 2,
      local_capture_id: "n1",
      owner_user_id: OWNER,
      origin: "new",
      base: null,
      rev: 1,
      acked_rev: 0,
      status: "idle",
      attachments: [],
    });
    expect(row.fields).toEqual({ ...EMPTY_FIELDS, text: "hi" });
    expect(await get(`${CAPTURE_NOTES_PREFIX}index`)).toEqual(["n1"]);
  });

  it("O2 a changing put moves rev and updated_at and clears the retry state; another member's row is refused", async () => {
    await newNote("n1");
    await patchRaw("n1", (r) => {
      r.last_error_code = "http";
      r.last_error = "x";
      r.next_attempt_at = 5;
      r.updated_at = "2026-01-01T00:00:00.000Z";
    });
    await putDeviceNote("n1", OWNER, { text: "changed" }, identityNew());
    const row = (await rawRow("n1"))!;
    expect(row.rev).toBe(2);
    expect(row.updated_at).not.toBe("2026-01-01T00:00:00.000Z");
    expect(row.last_error_code).toBeUndefined();
    expect(row.last_error).toBeNull();
    expect(row.next_attempt_at).toBeUndefined();
    const before = JSON.stringify(row);
    expect(await putDeviceNote("n1", "someone-else", { text: "evil" }, identityNew())).toBe("not_owner");
    expect(JSON.stringify(await rawRow("n1"))).toBe(before);
  });

  it("O3 addDeviceAttachment writes the Blob and the row together, creates the row, and uses randomUuid", async () => {
    __setCaptureNotesFaultForTests(() => {
      throw new Error("boom");
    });
    await expect(addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew())).rejects.toBeInstanceOf(
      CaptureOutboxError,
    );
    expect(await rawRow("n1")).toBeUndefined();
    expect(await blobKeysInStore()).toEqual([]);
    __setCaptureNotesFaultForTests(null);

    const orig = Object.getOwnPropertyDescriptor(globalThis.crypto, "randomUUID");
    Object.defineProperty(globalThis.crypto, "randomUUID", { value: undefined, configurable: true });
    try {
      const att = await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
      expect(att.local_attachment_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
      const row = (await rawRow("n1"))!;
      expect(row.attachments).toHaveLength(1);
      expect(row.attachment_added_in_session).toBe("sess-1");
      expect(await blobKeysInStore()).toEqual([att.blob_key]);
    } finally {
      if (orig) Object.defineProperty(globalThis.crypto, "randomUUID", orig);
      else delete (globalThis.crypto as { randomUUID?: unknown }).randomUUID;
    }
  });

  it("O4 size, count and device-total limits", async () => {
    await expect(
      addDeviceAttachment("n1", OWNER, new Blob([new Uint8Array(MAX_SINGLE_IMAGE_BYTES + 1)], { type: "image/png" }), "image", "image/png", identityNew()),
    ).rejects.toMatchObject({ code: "image_too_large" });
    await expect(
      addDeviceAttachment("n1", OWNER, new Blob([new Uint8Array(MAX_SINGLE_AUDIO_BYTES + 1)], { type: "audio/webm" }), "audio", "audio/webm", identityNew()),
    ).rejects.toMatchObject({ code: "voice_payload_too_large" });

    // another member's pending media fills the device
    await set(rowKeyOf("other"), {
      v: 2,
      local_capture_id: "other",
      origin: "new",
      owner_user_id: "owner-b",
      fields: { ...EMPTY_FIELDS },
      base: null,
      attachments: [
        { local_attachment_id: "big", kind: "image", mime_type: "image/png", size_bytes: 95 * 1024 * 1024, created_at: "x", blob_key: "lumogis:capture-notes:blob:big", state: "pending" },
      ],
      rev: 1,
      acked_rev: 0,
      created_at: "x",
      updated_at: "x",
      status: "idle",
      last_error: null,
    });
    await set(`${CAPTURE_NOTES_PREFIX}index`, ["other"]);
    await expect(
      addDeviceAttachment("n1", OWNER, new Blob([new Uint8Array(6 * 1024 * 1024)], { type: "image/png" }), "image", "image/png", identityNew()),
    ).rejects.toMatchObject({ code: "media_total_quota" });
    await del(rowKeyOf("other"));
    await del(`${CAPTURE_NOTES_PREFIX}index`);

    // eleven recordings for one member
    const att = Array.from({ length: 10 }, (_v, i) => ({
      local_attachment_id: `a${i}`, kind: "audio" as const, mime_type: "audio/webm", size_bytes: 1, created_at: "x", blob_key: `lumogis:capture-notes:blob:a${i}`, state: "pending" as const,
    }));
    await set(rowKeyOf("many"), {
      v: 2, local_capture_id: "many", origin: "new", owner_user_id: OWNER, fields: { ...EMPTY_FIELDS }, base: null, attachments: att,
      rev: 1, acked_rev: 0, created_at: "x", updated_at: "x", status: "idle", last_error: null,
    });
    await set(`${CAPTURE_NOTES_PREFIX}index`, ["many"]);
    await expect(addDeviceAttachment("n2", OWNER, webm(), "audio", "audio/webm", identityNew())).rejects.toMatchObject({
      code: "too_many_voice_clips",
    });
  });

  async function seedV1(id: string, extra: Record<string, unknown> = {}): Promise<void> {
    const idx = ((await get("lumogis:capture-outbox:index")) as string[] | undefined) ?? [];
    await set("lumogis:capture-outbox:index", [...idx, id]);
    await set(`lumogis:capture-outbox:meta:${id}`, {
      local_capture_id: id,
      kind: "text",
      created_at: "2026-11-08T00:00:00Z",
      status: "local_pending",
      last_error: null,
      owner_user_id: OWNER,
      ...extra,
    });
  }

  it("O5 a v1 text row becomes a v2 row; the v1 keys go; an unchecked url joins the text", async () => {
    await seedV1("v1a", { title: "T", text: "see", url: "example.com", tags: ["x"] });
    const rows = await listDeviceNotes(OWNER);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ local_capture_id: "v1a", from_v1: true, origin: "new", tags: ["x"], rev: 1, acked_rev: 0 });
    expect(rows[0]!.fields).toEqual({ title: "T", text: "see\nexample.com", url: null, in_chat: true, pinned: false });
    expect(await get("lumogis:capture-outbox:meta:v1a")).toBeUndefined();
    expect(await get("lumogis:capture-outbox:index")).toEqual([]);
  });

  it("O6 a failed v1 audio row becomes one pending attachment on the v1 blob key", async () => {
    await set("lumogis:capture-outbox:blob:att1", { v: 2, buffer: new Uint8Array([1, 2, 3]).buffer, type: "audio/webm" });
    await seedV1("v1b", {
      kind: "audio", local_attachment_id: "att1", mime_type: "audio/webm;codecs=opus", size_bytes: 3, status: "failed", text: "words",
    });
    const [row] = await listDeviceNotes(OWNER);
    expect(row!.status).toBe("idle");
    expect(row!.fields.text).toBe("words");
    expect(row!.attachments).toEqual([
      expect.objectContaining({ kind: "audio", state: "pending", blob_key: "lumogis:capture-outbox:blob:att1", mime_type: "audio/webm" }),
    ]);
    const blob = await getDeviceAttachmentBlob("v1b", OWNER, "att1");
    expect(blob?.size).toBe(3);
    // the browser case: a real Blob under the v1 key
    const real = new Blob([new Uint8Array([4, 5])], { type: "audio/webm" });
    expect(readStoredBlob(real)).toBe(real);
  });

  it("O7 the compose draft becomes one owned row; an empty draft leaves none", async () => {
    await set("lumogis:draft:capture:__quickcapture__", JSON.stringify({ title: "T", text: "B", url: "", tagsRaw: "a, b" }));
    const rows = await listDeviceNotes(OWNER);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ owner_user_id: OWNER, tags: ["a", "b"], origin: "new" });
    expect(rows[0]!.fields).toMatchObject({ title: "T", text: "B", url: null });
    expect(await get("lumogis:draft:capture:__quickcapture__")).toBeUndefined();

    await wipeStore();
    await set("lumogis:draft:capture:__quickcapture__", JSON.stringify({ title: "", text: "", url: "", tagsRaw: "" }));
    expect(await listDeviceNotes(OWNER)).toHaveLength(0);
    expect(await get("lumogis:draft:capture:__quickcapture__")).toBeUndefined();
  });

  it("O8 a new text note is POSTed empty, PATCHed, and its row stays, clean; the next edit sends one field", async () => {
    await newNote("n1", { title: "T" });
    const r = await sync();
    expect(r.rows.n1).toMatchObject({ kind: "uploaded", created: true });
    const [post, patch] = server.requests;
    expect(post).toMatchObject({ method: "POST", path: "/api/v1/captures" });
    expect(post!.bodyKeys).toEqual(["client_id"]);
    expect(patch!.method).toBe("PATCH");
    expect(patch!.bodyKeys.sort()).toEqual(["text", "title"]);
    const row = (await rawRow("n1"))!;
    expect(row.acked_rev).toBe(row.rev);
    expect(row.base).toEqual({ title: "T", text: "hello", url: null, in_chat: true, pinned: false });
    await putDeviceNote("n1", OWNER, { text: "hello 2" }, identityNew());
    expect((await rawRow("n1"))!.acked_rev).toBeLessThan((await rawRow("n1"))!.rev);
    await sync();
    const last = server.requests.at(-1)!;
    expect(last.method).toBe("PATCH");
    expect(last.bodyKeys).toEqual(["text"]);
  });

  it("O9 server_capture_id is stored before the PATCH", async () => {
    const events: string[] = [];
    __setCaptureNotesFaultForTests((l) => events.push(`tx:${l}`));
    const inner = server.fetch;
    const spy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      events.push(`req:${(init?.method ?? "GET").toUpperCase()}`);
      return inner(input, init);
    });
    client = makeClient(tokens, spy as unknown as typeof fetch, OWNER);
    await newNote("n1");
    await sync();
    const post = events.indexOf("req:POST");
    const patch = events.indexOf("req:PATCH");
    const created = events.indexOf("tx:created");
    expect(post).toBeGreaterThan(-1);
    expect(created).toBeGreaterThan(post);
    expect(created).toBeLessThan(patch);
  });

  it("O10 words before attachments; each part keeps its base type and exact size; finalise runs once", async () => {
    await newNote("n1");
    const a1 = await addDeviceAttachment("n1", OWNER, png(3), "image", "image/png", identityNew());
    const a2 = await addDeviceAttachment("n1", OWNER, png(5), "image", "image/png", identityNew());
    const a3 = await addDeviceAttachment("n1", OWNER, webm(7), "audio", "audio/webm;codecs=opus", identityNew());
    __setCaptureNotesFaultForTests((l) => labels.push(l));
    const r = await sync();
    expect(r.rows.n1).toMatchObject({ kind: "uploaded" });
    expect(server.requests.map((q) => q.method)).toEqual(["POST", "PATCH", "POST", "POST", "POST"]);
    const uploads = server.requests.slice(2);
    expect(uploads.map((u) => u.clientAttachmentId)).toEqual([a1.local_attachment_id, a2.local_attachment_id, a3.local_attachment_id]);
    expect(uploads.map((u) => u.partType)).toEqual(["image/png", "image/png", "audio/webm"]);
    expect(uploads.map((u) => u.partSize)).toEqual([3, 5, 7]);
    const row = (await rawRow("n1"))!;
    expect(row.attachments.every((a) => a.state === "uploaded" && a.blob_key === null && a.server_attachment_id)).toBe(true);
    expect(await blobKeysInStore()).toEqual([]);
    expect(labels.filter((l) => l === "finalise")).toHaveLength(1);
    expect(row.acked_rev).toBe(row.rev);
  });

  it("O11 a crash after the POST keeps the id; the next sync does not POST again", async () => {
    await newNote("n1");
    server.failNext({ type: "network" }, 1, (q) => q.method === "PATCH");
    const r = await sync();
    expect(r.rows.n1).toMatchObject({ kind: "pending" });
    expect((await rawRow("n1"))!.server_capture_id).toBeTruthy();
    await sync();
    expect(server.requests.filter((q) => q.method === "POST" && q.path === "/api/v1/captures")).toHaveLength(1);
    expect(server.noteByClientId("n1")!.text).toBe("hello");
  });

  it("O12 a crash after one of two uploads uploads only the second next time", async () => {
    await newNote("n1");
    const a1 = await addDeviceAttachment("n1", OWNER, png(3), "image", "image/png", identityNew());
    const a2 = await addDeviceAttachment("n1", OWNER, png(4), "image", "image/png", identityNew());
    server.failNext({ type: "network" }, 1, (q) => q.clientAttachmentId === a2.local_attachment_id);
    await sync();
    await sync();
    const sentIds = server.requests.filter((q) => q.clientAttachmentId).map((q) => q.clientAttachmentId);
    expect(sentIds.filter((x) => x === a1.local_attachment_id)).toHaveLength(1);
    expect(sentIds.filter((x) => x === a2.local_attachment_id)).toHaveLength(2);
    expect(server.noteByClientId("n1")!.attachments).toHaveLength(2);
  });

  it("O13 no words, one photo, in_chat true: no PATCH", async () => {
    await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    await sync();
    expect(server.requests.map((q) => q.method)).toEqual(["POST", "POST"]);
    expect((await rawRow("n1"))!.base).toEqual(EMPTY_FIELDS);
  });

  it("O14 an expired lease is taken over; a live lease of another tab is skipped (busy)", async () => {
    await newNote("n1");
    await patchRaw("n1", (r) => {
      r.status = "syncing";
      r.sync_lease = { tab_id: "dead-tab", until: clock.now() - 1 };
    });
    expect((await sync()).rows.n1).toMatchObject({ kind: "uploaded" });
    await newNote("n2");
    await patchRaw("n2", (r) => {
      r.status = "syncing";
      r.sync_lease = { tab_id: "live-tab", until: clock.now() + 10_000 };
    });
    server.requests.length = 0;
    expect((await sync()).rows.n2).toEqual({ kind: "skipped", reason: "busy" });
    expect(server.requests).toHaveLength(0);
  });

  it("O15 the session member changes before the POST: stopped, no request, no lease left", async () => {
    await newNote("n1");
    let n = 0;
    vi.spyOn(client, "getSessionUserId").mockImplementation(() => {
      n += 1;
      return n <= 2 ? OWNER : "someone-else";
    });
    const r = await sync();
    expect(r.stopped).toBe(true);
    expect(server.requests).toHaveLength(0);
    const row = (await rawRow("n1"))!;
    expect(row.sync_lease).toBeUndefined();
    expect(row.status).toBe("idle");
  });

  it("O16 the session member changes between the PATCH and the upload: stopped; the row keeps its id and base", async () => {
    await newNote("n1");
    await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    const inner = server.fetch;
    client = makeClient(
      tokens,
      (async (input: RequestInfo | URL, init?: RequestInit) => {
        const res = await inner(input, init);
        if ((init?.method ?? "").toUpperCase() === "PATCH") client.setSessionUserId("someone-else");
        return res;
      }) as typeof fetch,
      OWNER,
    );
    const r = await sync();
    expect(r.stopped).toBe(true);
    expect(server.requests.map((q) => q.method)).toEqual(["POST", "PATCH"]);
    const row = (await rawRow("n1"))!;
    expect(row.server_capture_id).toBeTruthy();
    expect(row.base).toMatchObject({ text: "hello" });
    expect(row.sync_lease).toBeUndefined();
  });

  it("O17 an ownerless row is never sent by an automatic run; claimed, it is sent by an onlyIds run", async () => {
    await seedV1("legacy", { text: "old", owner_user_id: undefined });
    await listDeviceNotes(OWNER); // moves it to v2, still ownerless
    expect((await rawRow("legacy"))!.owner_user_id).toBeUndefined();
    expect((await listLegacyOutboxItems()).map((r) => r.local_capture_id)).toEqual(["legacy"]);
    await sync();
    expect(server.requests).toHaveLength(0);
    expect(await claimLegacyOutboxItem("legacy", OWNER)).toBe(true);
    expect(await listLegacyOutboxItems()).toEqual([]);
    await sync({ onlyIds: ["legacy"] });
    expect(server.noteByClientId("legacy")!.text).toBe("old");
  });

  it("O18 a from_v1 row whose POST answers 200 sends no PATCH, uploads its recording, and ends clean", async () => {
    await set("lumogis:capture-outbox:blob:att1", { v: 2, buffer: new Uint8Array([1, 2, 3]).buffer, type: "audio/webm" });
    await seedV1("v1c", { kind: "audio", local_attachment_id: "att1", mime_type: "audio/webm", size_bytes: 3, text: "old words" });
    server.seed({ id: "srv-old", client_id: "v1c", text: "old words, newer on the server" });
    const r = await sync();
    expect(r.rows.v1c).toMatchObject({ kind: "uploaded", created: true });
    expect(server.requests.map((q) => q.method)).toEqual(["POST", "POST"]);
    expect(server.notes.get("srv-old")!.text).toBe("old words, newer on the server");
    expect(server.notes.get("srv-old")!.attachments).toHaveLength(1);
    const row = (await rawRow("v1c"))!;
    expect(row.acked_rev).toBe(row.rev);
  });

  it("O19 a missing Blob rejects that attachment; the words and the other rows still upload", async () => {
    await newNote("n1");
    const att = await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    await newNote("n2", { text: "second" });
    await del(att.blob_key!);
    const r = await sync();
    expect(r.rows.n1).toMatchObject({ kind: "uploaded", rejected: [att.local_attachment_id] });
    expect(r.rows.n2).toMatchObject({ kind: "uploaded" });
    expect(server.noteByClientId("n1")!.text).toBe("hello");
    const row = (await rawRow("n1"))!;
    expect(row.attachments[0]).toMatchObject({ state: "rejected", error: "A photo or recording for this note is missing on this device." });
    expect(row.last_error_code).toBe("rejected");
    expect(row.acked_rev).toBe(row.rev); // the words are on the server; the row is not clean only for the item
  });

  it("O20 discarding an edit row removes only the row; a new row goes with its Blobs", async () => {
    await putDeviceNote("edit-s9", OWNER, { text: "changed" }, { origin: "edit", serverCaptureId: "s9", base: { ...EMPTY_FIELDS, text: "orig" }, sessionId: "s" });
    await discardOutboxItem("edit-s9", OWNER);
    expect(await rawRow("edit-s9")).toBeUndefined();
    expect(server.requests).toHaveLength(0);
    await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    expect(await blobKeysInStore()).toHaveLength(1);
    await discardOutboxItem("n1", OWNER);
    expect(await rawRow("n1")).toBeUndefined();
    expect(await blobKeysInStore()).toEqual([]);
    expect(await get(`${CAPTURE_NOTES_PREFIX}index`)).toEqual([]);
  });

  it("O21 every write emits a change event and posts one BroadcastChannel message", async () => {
    const seen: Array<{ localId: string | null; local: boolean }> = [];
    const off = onDeviceNotesChanged((e) => seen.push(e));
    const other = new (globalThis as unknown as { BroadcastChannel: typeof FakeChannel }).BroadcastChannel("lumogis-capture-notes");
    const msgs: unknown[] = [];
    other.onmessage = (ev) => msgs.push(ev.data);
    await putDeviceNote("n1", OWNER, { text: "a" }, identityNew());
    await settle();
    expect(seen).toEqual([{ localId: "n1", local: true }]);
    expect(msgs).toHaveLength(1);
    // another tab's message is a remote change
    other.postMessage({ tab: "another-tab", localId: "n9" });
    await settle();
    expect(seen.at(-1)).toEqual({ localId: "n9", local: false });
    off();
  });

  it("O22 a network failure on the first row's POST stops the run before the second row", async () => {
    await newNote("n1");
    await newNote("n2");
    server.failNext({ type: "network" }, 1);
    const r = await sync();
    expect(r).toMatchObject({ unreachable: true, stopped: false });
    expect(server.requests).toHaveLength(1);
    const row = (await rawRow("n1"))!;
    expect(row.status).toBe("idle");
    expect(row.sync_lease).toBeUndefined();
  });

  it("O23 a 502 on the PATCH stops the run and leaves the row pending, not failed", async () => {
    await newNote("n1");
    server.failNext({ type: "status", status: 502 }, 1, (q) => q.method === "PATCH");
    const r = await sync();
    expect(r.unreachable).toBe(true);
    expect(r.rows.n1).toMatchObject({ kind: "pending", reason: "unreachable" });
    expect((await rawRow("n1"))!.last_error_code).toBeUndefined();
  });

  it("O24 a 500 backs that row off (30 s, then 60 s) while the next row still uploads", async () => {
    await newNote("n1");
    await newNote("n2", { text: "two" });
    await patchRaw("n2", (r) => {
      r.updated_at = new Date(Date.now() + 1000).toISOString(); // n2 after n1
    });
    server.failNext({ type: "status", status: 500 }, 1, (q) => q.method === "PATCH");
    const r1 = await sync();
    expect(r1.rows.n1).toMatchObject({ kind: "pending", reason: "server_error" });
    expect(r1.rows.n2).toMatchObject({ kind: "uploaded" });
    expect((await rawRow("n1"))!.next_attempt_at).toBe(clock.now() + 30_000);
    expect((await sync()).rows.n1).toEqual({ kind: "skipped", reason: "backoff" });
    await clock.advance(30_001);
    server.failNext({ type: "status", status: 503 }, 1, (q) => q.method === "PATCH");
    await sync();
    expect((await rawRow("n1"))!.next_attempt_at).toBe(clock.now() + 60_000);
    await putDeviceNote("n1", OWNER, { text: "edited" }, identityNew());
    expect((await rawRow("n1"))!.next_attempt_at).toBeUndefined();
  });

  it("O25 a 415 rejects that upload only; an automatic run skips the row until the item is removed", async () => {
    await newNote("n1");
    const a1 = await addDeviceAttachment("n1", OWNER, png(3), "image", "image/png", identityNew());
    const a2 = await addDeviceAttachment("n1", OWNER, png(4), "image", "image/png", identityNew());
    server.failNext({ type: "status", status: 415, body: { detail: { error: "mime_type_not_allowed" } } }, 1, (q) => q.clientAttachmentId === a1.local_attachment_id);
    const r = await sync();
    expect(r.rows.n1).toMatchObject({ kind: "uploaded", rejected: [a1.local_attachment_id] });
    const row = (await rawRow("n1"))!;
    expect(row.attachments.map((a) => a.state)).toEqual(["rejected", "uploaded"]);
    expect(row.last_error_code).toBe("rejected");
    expect(a2.local_attachment_id).toBeTruthy();
    expect((await sync()).rows.n1).toEqual({ kind: "skipped", reason: "error_code" });
    expect(await removePendingAttachment("n1", OWNER, a1.local_attachment_id)).toBe("removed");
    expect((await rawRow("n1"))!.last_error_code).toBeUndefined();
    expect((await sync()).rows.n1).toMatchObject({ kind: "uploaded", rejected: [] });
    const fin = (await rawRow("n1"))!;
    expect(fin.acked_rev).toBe(fin.rev);
  });

  it("O26 a change between the PATCH and the finalise step is sent in a repeat; three changes leave it pending 'changing'", async () => {
    await newNote("n1", { text: "a" });
    await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    const h = server.hold((q) => q.method === "PATCH");
    const running = sync();
    await h.reached;
    await putDeviceNote("n1", OWNER, { title: "T2" }, identityNew());
    h.release();
    const r = await running;
    expect(r.rows.n1).toMatchObject({ kind: "uploaded" });
    const patches = server.requests.filter((q) => q.method === "PATCH");
    expect(patches).toHaveLength(2);
    expect(patches[1]!.bodyKeys).toEqual(["title"]);
    const row = (await rawRow("n1"))!;
    expect(row.acked_rev).toBe(row.rev);

    // three changes, one before every finalise
    await newNote("n2", { text: "x" });
    const holds = [1, 2, 3].map(() => server.hold((q) => q.method === "PATCH"));
    const run2 = sync({ onlyIds: ["n2"] });
    for (let i = 0; i < 3; i += 1) {
      await holds[i]!.reached;
      await putDeviceNote("n2", OWNER, { text: `x${i}` }, identityNew());
      holds[i]!.release();
    }
    const r2 = await run2;
    expect(r2.rows.n2).toMatchObject({ kind: "pending", reason: "changing" });
    const pending = (await rawRow("n2"))!;
    expect(pending.sync_lease).toBeUndefined();
    expect(pending.acked_rev).toBeLessThan(pending.rev);
  });

  it("O27 an attachment added between the uploads and the finalise step is uploaded in the repeat", async () => {
    await newNote("n1");
    await addDeviceAttachment("n1", OWNER, png(3), "image", "image/png", identityNew());
    const h = server.hold((q) => !!q.clientAttachmentId);
    const running = sync();
    await h.reached;
    const second = await addDeviceAttachment("n1", OWNER, png(4), "image", "image/png", identityNew());
    h.release();
    const r = await running;
    expect(r.rows.n1).toMatchObject({ kind: "uploaded" });
    expect(server.noteByClientId("n1")!.attachments.map((a) => a.client_attachment_id)).toContain(second.local_attachment_id);
    expect(server.noteByClientId("n1")!.attachments).toHaveLength(2);
  });

  it("O28 a pending attachment removed while its upload is in flight is deleted on the server when the upload lands", async () => {
    await newNote("n1");
    const att = await addDeviceAttachment("n1", OWNER, png(3), "image", "image/png", identityNew());
    const h = server.hold((q) => q.clientAttachmentId === att.local_attachment_id);
    const running = sync();
    await h.reached;
    expect(await removePendingAttachment("n1", OWNER, att.local_attachment_id)).toBe("removed");
    h.release();
    await running;
    const del404 = server.requests.filter((q) => q.method === "DELETE");
    expect(del404).toHaveLength(1);
    expect(server.noteByClientId("n1")!.attachments).toHaveLength(0);
    expect((await rawRow("n1"))!.attachments).toHaveLength(0);
    expect(await blobKeysInStore()).toEqual([]);
  });

  it("O29 two tabs: the second answers busy while the first sends; a dead tab's lease is taken over", async () => {
    await newNote("n1");
    vi.resetModules();
    const tabB: OutboxModule = await import("../../src/pwa/captureOutbox");
    const h = server.hold((q) => q.method === "PATCH");
    const running = sync();
    await h.reached;
    const clientB = makeClient(tokens, server.fetch, OWNER);
    const rb = await tabB.syncDeviceNotes(clientB, OWNER, { clock });
    expect(rb.rows.n1).toEqual({ kind: "skipped", reason: "busy" });
    h.release();
    expect((await running).rows.n1).toMatchObject({ kind: "uploaded" });

    // the first tab "dies" holding the lease
    await newNote("n2", { text: "two" });
    await patchRaw("n2", (r) => {
      r.status = "syncing";
      r.sync_lease = { tab_id: "dead-tab", until: clock.now() + 60_000 };
    });
    expect((await tabB.syncDeviceNotes(clientB, OWNER, { clock })).rows.n2).toEqual({ kind: "skipped", reason: "busy" });
    await clock.advance(61_000);
    expect((await tabB.syncDeviceNotes(clientB, OWNER, { clock })).rows.n2).toMatchObject({ kind: "uploaded" });
    expect(server.maxOverlap()).toBeLessThanOrEqual(1);
  });

  it("O30 an upload completion that finds its attachment already uploaded writes nothing", async () => {
    await newNote("n1");
    const att = await addDeviceAttachment("n1", OWNER, png(3), "image", "image/png", identityNew());
    const h = server.hold((q) => q.clientAttachmentId === att.local_attachment_id);
    const running = sync();
    await h.reached;
    await patchRaw("n1", (r) => {
      r.attachments[0]!.state = "uploaded";
      r.attachments[0]!.server_attachment_id = "from-another-tab";
      r.attachments[0]!.blob_key = null;
    });
    h.release();
    await running;
    expect((await rawRow("n1"))!.attachments[0]).toMatchObject({ state: "uploaded", server_attachment_id: "from-another-tab" });

    // and a 415 for an attachment another tab already uploaded never turns it rejected
    await newNote("n3", { text: "three" });
    const att3 = await addDeviceAttachment("n3", OWNER, png(3), "image", "image/png", identityNew());
    server.failNext({ type: "status", status: 415 }, 1, (q) => q.clientAttachmentId === att3.local_attachment_id);
    const h3 = server.hold((q) => q.clientAttachmentId === att3.local_attachment_id);
    const run3 = sync({ onlyIds: ["n3"] });
    await h3.reached;
    await patchRaw("n3", (r) => {
      r.attachments[0]!.state = "uploaded";
      r.attachments[0]!.server_attachment_id = "other";
      r.attachments[0]!.blob_key = null;
    });
    h3.release();
    await run3;
    expect((await rawRow("n3"))!.attachments[0]!.state).toBe("uploaded");
  });

  it("O31 an edit row whose text changed sends PATCH {text} only", async () => {
    server.seed({ id: "n1", title: "Title", text: "orig" });
    const base = { title: "Title", text: "orig", url: null, in_chat: true, pinned: false };
    await putDeviceNote("edit-n1", OWNER, { text: "new" }, { origin: "edit", serverCaptureId: "n1", base, sessionId: "s" });
    await sync();
    expect(server.requests.map((q) => q.method)).toEqual(["PATCH"]);
    expect(server.requests[0]!.bodyKeys).toEqual(["text"]);
    expect(server.notes.get("n1")!.text).toBe("new");
  });

  it("O32 a field cleared after an acknowledged PATCH is sent as null", async () => {
    await newNote("n1", { title: "T" });
    await sync();
    await putDeviceNote("n1", OWNER, { title: "" }, identityNew());
    await sync();
    const last = server.requests.at(-1)!;
    expect(last.method).toBe("PATCH");
    expect(last.body).toEqual({ title: null });
  });

  it("O33 against the pre-P10 rule a replayed POST that answers 409 keeps the row with code conflict", async () => {
    server.preP10 = true;
    server.seed({ id: "srv-x", client_id: "n1", text: "already there" });
    await newNote("n1");
    const r = await sync();
    expect(r.rows.n1).toMatchObject({ kind: "failed", code: "conflict" });
    const row = (await rawRow("n1"))!;
    expect(row.last_error_code).toBe("conflict");
    expect(row.sync_lease).toBeUndefined();
  });

  it("O34 removeIfClean, purgeCleanRows and the 1-hour purge", async () => {
    await newNote("n1");
    await sync();
    expect(await removeIfClean("n1", OWNER)).toBe(true);
    const sid = server.noteByClientId("n1")!.id;
    expect(await getMovedServerId("n1")).toBe(sid);
    expect(await rawRow("n1")).toBeUndefined();

    server.seed({ id: "e1", text: "x" });
    const base = { ...EMPTY_FIELDS, text: "x" };
    await putDeviceNote("edit-e1", OWNER, { text: "y" }, { origin: "edit", serverCaptureId: "e1", base, sessionId: "s" });
    await newNote("pend", { text: "unsent" });
    await sync({ onlyIds: ["edit-e1"] });
    expect(await removeIfClean("pend", OWNER)).toBe(false);
    expect(await removeIfClean("edit-e1", OWNER)).toBe(true);
    expect(await get(`${CAPTURE_NOTES_PREFIX}moved:edit-e1`)).toBeUndefined();
    expect(await getMovedServerId("edit-e1")).toBe("e1");

    // purgeCleanRows: clean rows of every member go; pending stays; a row pending only for a rejected item is blanked
    await newNote("c1", { text: "secret one" });
    await sync({ onlyIds: ["c1"] });
    await set(rowKeyOf("c2"), { ...((await rawRow("c1"))!), local_capture_id: "c2", owner_user_id: "owner-b", fields: { ...EMPTY_FIELDS, text: "secret two" } });
    await set(`${CAPTURE_NOTES_PREFIX}index`, [...((await get(`${CAPTURE_NOTES_PREFIX}index`)) as string[]), "c2"]);
    await newNote("rej", { text: "secret three" });
    const att = await addDeviceAttachment("rej", OWNER, png(), "image", "image/png", identityNew());
    await del(att.blob_key!);
    await sync({ onlyIds: ["rej"] }); // rejects the missing file; words uploaded
    await purgeCleanRows();
    expect(await rawRow("c1")).toBeUndefined();
    expect(await rawRow("c2")).toBeUndefined();
    expect(await rawRow("pend")).toBeDefined();
    const rej = (await rawRow("rej"))!;
    expect(rej.fields).toEqual(EMPTY_FIELDS);
    const everything = JSON.stringify(await Promise.all((await keys()).map((k) => get(k))));
    expect(everything).not.toContain("secret");

    // 1-hour purge: clean rows of A and B older than an hour go; moved records older than 7 days go
    const old = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
    await newNote("oldA", { text: "a" });
    await sync({ onlyIds: ["oldA"] });
    await patchRaw("oldA", (r) => {
      r.updated_at = old;
    });
    await set(rowKeyOf("oldB"), { ...((await rawRow("oldA"))!), local_capture_id: "oldB", owner_user_id: "owner-b" });
    await set(`${CAPTURE_NOTES_PREFIX}index`, [...((await get(`${CAPTURE_NOTES_PREFIX}index`)) as string[]), "oldB"]);
    await set(`${CAPTURE_NOTES_PREFIX}moved:ancient`, { server_capture_id: "z", at: new Date(Date.now() - 8 * 86_400_000).toISOString() });
    await listDeviceNotes(OWNER);
    expect(await rawRow("oldA")).toBeUndefined();
    expect(await rawRow("oldB")).toBeUndefined();
    expect(await get(`${CAPTURE_NOTES_PREFIX}moved:ancient`)).toBeUndefined();
  });

  it("O35 findRowForServerId finds a new note's row once it has an id; two tabs creating edit-<id> leave one row with both changes", async () => {
    await newNote("n1");
    await sync();
    const sid = server.noteByClientId("n1")!.id;
    expect((await findRowForServerId(sid, OWNER))!.local_capture_id).toBe("n1");

    vi.resetModules();
    const tabB: OutboxModule = await import("../../src/pwa/captureOutbox");
    const base = { ...EMPTY_FIELDS, text: "o" };
    const ident: RowIdentity = { origin: "edit", serverCaptureId: "e5", base, sessionId: "s" };
    await Promise.all([
      putDeviceNote("edit-e5", OWNER, { title: "T" }, ident),
      tabB.putDeviceNote("edit-e5", OWNER, { text: "tb" }, ident),
    ]);
    const row = (await rawRow("edit-e5"))!;
    expect(row.fields).toMatchObject({ title: "T", text: "tb" });
    const idx = (await get(`${CAPTURE_NOTES_PREFIX}index`)) as string[];
    expect(idx.filter((x) => x === "edit-e5")).toHaveLength(1);
  });

  it("O36 a 32 000-character text round-trips through the row and the PATCH", async () => {
    const long = "x".repeat(32_000);
    await newNote("n1", { text: long });
    expect((await getDeviceNote("n1", OWNER))!.fields.text).toHaveLength(32_000);
    await sync();
    expect(server.noteByClientId("n1")!.text).toHaveLength(32_000);
  });

  it("O37 the upload timeout scales with size", async () => {
    expect(uploadTimeoutMs(25 * 1024 * 1024)).toBeGreaterThanOrEqual(200_000);
    expect(uploadTimeoutMs(1024 * 1024)).toBe(120_000);
  });

  it("a request that hangs ends as a timeout and backs the row off", async () => {
    await newNote("n1");
    server.failNext({ type: "hang" }, 1, (q) => q.method === "PATCH");
    const running = sync();
    await settle();
    await clock.advance(30_001);
    const r = await running;
    expect(r.rows.n1).toMatchObject({ kind: "pending", reason: "timeout" });
    expect((await rawRow("n1"))!.next_attempt_at).toBeGreaterThan(clock.now());
  });

  it("O38 two tabs write different fields of one edit row offline: the row holds both and one PATCH sends both", async () => {
    server.seed({ id: "e7", title: "", text: "o" });
    const ident: RowIdentity = { origin: "edit", serverCaptureId: "e7", base: { ...EMPTY_FIELDS, text: "o" }, sessionId: "s" };
    vi.resetModules();
    const tabB: OutboxModule = await import("../../src/pwa/captureOutbox");
    await putDeviceNote("edit-e7", OWNER, { title: "from A" }, ident);
    await tabB.putDeviceNote("edit-e7", OWNER, { text: "from B" }, ident);
    await putDeviceNote("edit-e7", OWNER, { title: "from A" }, ident); // an equal write reverts nothing
    expect((await rawRow("edit-e7"))!.fields).toMatchObject({ title: "from A", text: "from B" });
    await sync();
    const patches = server.requests.filter((q) => q.method === "PATCH");
    expect(patches).toHaveLength(1);
    expect(patches[0]!.bodyKeys.sort()).toEqual(["text", "title"]);
    expect(server.notes.get("e7")).toMatchObject({ title: "from A", text: "from B" });
  });

  it("O39 protocol writes and markAttachmentRemoved never move rev or updated_at", async () => {
    await newNote("n1");
    const att = await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    const before = (await rawRow("n1"))!;
    await sync();
    const after = (await rawRow("n1"))!;
    expect([after.rev, after.updated_at]).toEqual([before.rev, before.updated_at]);
    expect(after.acked_rev).toBe(after.rev);
    await markAttachmentRemoved("n1", OWNER, att.local_attachment_id);
    const removed = (await rawRow("n1"))!;
    expect([removed.rev, removed.updated_at, removed.acked_rev]).toEqual([after.rev, after.updated_at, after.acked_rev]);
    expect(removed.attachments).toHaveLength(0);
    await putDeviceNote("n1", OWNER, { text: "hello" }, identityNew()); // equal value
    const equal = (await rawRow("n1"))!;
    expect([equal.rev, equal.updated_at]).toEqual([after.rev, after.updated_at]);
  });

  it("O40 a 1 MiB Blob round-trips as bytes; blobToStored works without Blob.arrayBuffer", async () => {
    const mib = new Blob([new Uint8Array(1024 * 1024).fill(3)], { type: "image/png" });
    const att = await addDeviceAttachment("n1", OWNER, mib, "image", "image/png", identityNew());
    const back = await getDeviceAttachmentBlob("n1", OWNER, att.local_attachment_id);
    expect(back).toBeInstanceOf(Blob);
    expect(back!.size).toBe(1024 * 1024);
    expect(back!.type).toBe("image/png");
    expect(await getDeviceAttachmentBlob("n1", "someone-else", att.local_attachment_id)).toBeNull();
    const proto = Blob.prototype as unknown as { arrayBuffer?: unknown };
    const saved = Object.getOwnPropertyDescriptor(proto, "arrayBuffer");
    Object.defineProperty(proto, "arrayBuffer", { value: undefined, configurable: true });
    try {
      const stored = await blobToStored(png(5));
      expect(stored.buffer.byteLength).toBe(5);
      expect(readStoredBlob(stored)!.size).toBe(5);
    } finally {
      if (saved) Object.defineProperty(proto, "arrayBuffer", saved);
      else delete proto.arrayBuffer;
    }
  });

  it("O41 the lease before a 25 MiB upload runs at least 230 s; another tab at +200 s still sees busy", async () => {
    await newNote("n1");
    const att = await addDeviceAttachment("n1", OWNER, webm(4), "audio", "audio/webm", identityNew());
    await patchRaw("n1", (r) => {
      r.attachments[0]!.size_bytes = 25 * 1024 * 1024;
    });
    const h = server.hold((q) => q.clientAttachmentId === att.local_attachment_id);
    const t0 = clock.now();
    const running = sync();
    await h.reached;
    const lease = (await rawRow("n1"))!.sync_lease!;
    expect(lease.until).toBeGreaterThanOrEqual(t0 + 230_000);
    vi.resetModules();
    const tabB: OutboxModule = await import("../../src/pwa/captureOutbox");
    const clockB = makeClock(t0 + 200_000);
    const rb = await tabB.syncDeviceNotes(makeClient(tokens, server.fetch, OWNER), OWNER, { clock: clockB });
    expect(rb.rows.n1).toEqual({ kind: "skipped", reason: "busy" });
    h.release();
    await running;
  });

  it("O42 a session that ends mid-run leaves no lease; the same member's next run sends at once", async () => {
    await newNote("n1");
    await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    const inner = server.fetch;
    client = makeClient(
      tokens,
      (async (input: RequestInfo | URL, init?: RequestInit) => {
        const res = await inner(input, init);
        if ((init?.method ?? "").toUpperCase() === "PATCH") client.setSessionUserId(null);
        return res;
      }) as typeof fetch,
      OWNER,
    );
    const r = await sync();
    expect(r.stopped).toBe(true);
    const row = (await rawRow("n1"))!;
    expect(row.sync_lease).toBeUndefined();
    expect(row.status).toBe("idle");
    client.setSessionUserId(OWNER);
    server.requests.length = 0;
    expect((await sync()).rows.n1).toMatchObject({ kind: "uploaded" });
    expect(server.requests.some((q) => q.clientAttachmentId)).toBe(true);
  });

  it("O43 an automatic run skips a row open in this tab; an onlyIds run and the release do not", async () => {
    await newNote("n1");
    const release = registerOpenRow("n1");
    const r1 = await sync();
    expect(r1.rows.n1).toEqual({ kind: "skipped", reason: "open" });
    expect(server.requests).toHaveLength(0);
    expect((await sync({ onlyIds: ["n1"] })).rows.n1).toMatchObject({ kind: "uploaded" });
    release();
    await putDeviceNote("n1", OWNER, { text: "again" }, identityNew());
    expect((await sync()).rows.n1).toMatchObject({ kind: "uploaded" });

    // the 1-hour purge keeps a registered clean row
    await patchRaw("n1", (r) => {
      r.updated_at = new Date(Date.now() - 2 * 3600_000).toISOString();
    });
    const rel2 = registerOpenRow("n1");
    await listDeviceNotes(OWNER);
    expect(await rawRow("n1")).toBeDefined();
    rel2();
    await listDeviceNotes(OWNER);
    expect(await rawRow("n1")).toBeUndefined();
  });

  it("O44 a 201 create sets base to the empty fields; a non-v1 200 replay leaves base null and sends every field", async () => {
    await addDeviceAttachment("n1", OWNER, png(), "image", "image/png", identityNew());
    await sync();
    expect((await rawRow("n1"))!.base).toEqual(EMPTY_FIELDS);

    server.seed({ id: "srv-r", client_id: "n2", text: "an earlier PATCH landed" });
    await newNote("n2", { text: "a" });
    await sync();
    const patch = server.requests.filter((q) => q.method === "PATCH").at(-1)!;
    expect(patch.bodyKeys.sort()).toEqual(["in_chat", "pinned", "text", "title", "url"]);
    expect(server.notes.get("srv-r")!.text).toBe("a");
  });

  it("O45 navigator.storage.persist is asked once for the first row without a server id, and never when missing", async () => {
    const persist = vi.fn(async () => true);
    Object.defineProperty(navigator, "storage", { value: { persist }, configurable: true });
    try {
      await newNote("n1");
      await newNote("n2");
      expect(persist).toHaveBeenCalledTimes(1);
      __resetCaptureNotesForTests();
      Object.defineProperty(navigator, "storage", { value: undefined, configurable: true });
      await expect(newNote("n3")).resolves.toBeUndefined();
    } finally {
      delete (navigator as unknown as { storage?: unknown }).storage;
    }
  });

  it("W17 a row stored before pinning reads as not pinned everywhere and sends no pin", async () => {
    server.seed({ id: "srv-old", title: null, text: "orig", pinned: true });
    const old = { title: "", text: "orig", url: null, in_chat: true };
    await set(rowKeyOf("old"), {
      v: 2, local_capture_id: "old", origin: "edit", owner_user_id: OWNER, server_capture_id: "srv-old",
      fields: { ...old, text: "changed" }, base: old, attachments: [],
      rev: 1, acked_rev: 0, created_at: "x", updated_at: "x", status: "idle", last_error: null,
    });
    await set(`${CAPTURE_NOTES_PREFIX}index`, ["old"]);

    const [listed] = await listDeviceNotes(OWNER);
    expect([listed!.fields.pinned, listed!.base!.pinned]).toEqual([false, false]);
    const read = (await getDeviceNote("old", OWNER))!;
    expect([read.fields.pinned, read.base!.pinned]).toEqual([false, false]);

    await sync();
    expect(server.requests.map((q) => q.bodyKeys)).toEqual([["text"]]);
    expect(server.notes.get("srv-old")!.pinned).toBe(true); // untouched
    const after = (await rawRow("old"))!;
    expect([after.fields.pinned, after.base!.pinned]).toEqual([false, false]);
  });

  it("W18 a tick from one writer and a pin from another both stay in the row and go in one PATCH", async () => {
    server.seed({ id: "s2", text: "- [ ] milk" });
    const base = { title: "", text: "- [ ] milk", url: null, in_chat: true, pinned: false };
    const identity = { origin: "edit" as const, serverCaptureId: "s2", base, sessionId: "s" };
    await putDeviceNote("edit-s2", OWNER, { text: "- [x] milk" }, identity);
    await putDeviceNote("edit-s2", OWNER, { pinned: true }, identity);
    expect((await rawRow("edit-s2"))!.fields).toMatchObject({ text: "- [x] milk", pinned: true });
    const r = await sync();
    expect(server.requests.map((q) => q.method)).toEqual(["PATCH"]);
    expect(server.requests[0]!.bodyKeys.sort()).toEqual(["pinned", "text"]);
    expect(r.rows["edit-s2"]).toMatchObject({ kind: "uploaded", uploadedNow: 0 });
  });

  it("an upload counts itself once; a later words-only save counts none", async () => {
    await newNote("n1", { title: "T" });
    await addDeviceAttachment("n1", OWNER, new Blob([new Uint8Array(8)], { type: "image/png" }), "image", "image/png", identityNew());
    expect((await sync()).rows.n1).toMatchObject({ kind: "uploaded", uploadedNow: 1 });
    await putDeviceNote("n1", OWNER, { title: "T2" }, identityNew());
    const again = (await sync()).rows.n1;
    expect(again).toMatchObject({ kind: "uploaded", uploadedNow: 0 });
  });
});
