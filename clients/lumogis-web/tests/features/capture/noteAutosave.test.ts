// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — the note engine (LUM-977 step 2b, N1–N34): a manual clock through `deps.timers` and the
// protocol's `clock` (never the default `vi.useFakeTimers()`, which fakes `setImmediate` and stalls
// fake-indexeddb), the real device-note store on fake-indexeddb, and `fakeCaptureServer`.

import { delMany, get, keys, set } from "idb-keyval";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { deleteCaptureAttachment, getCapture } from "../../../src/api/captures";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import {
  createNoteEngine,
  GONE_COPY,
  type EngineDeps,
  type NoteEngine,
  type NoteEngineOptions,
} from "../../../src/features/capture/noteAutosave";
import * as outbox from "../../../src/pwa/captureOutbox";
import { requestCaptureSync } from "../../../src/pwa/useCaptureOutboxAutoSync";
import { createFakeCaptureServer, type FakeCaptureServer } from "../../pwa/fakeCaptureServer";

vi.mock("../../../src/pwa/useCaptureOutboxAutoSync", () => ({ requestCaptureSync: vi.fn() }));

type OutboxModule = typeof outbox;
type Fields = outbox.NoteFields;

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

function makeClock(start = 1_000_000) {
  let t = start;
  let seq = 0;
  const timers = new Map<number, { at: number; fn: () => void }>();
  return {
    now: () => t,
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
        if (tm.at <= t && timers.has(id)) {
          timers.delete(id);
          tm.fn();
        }
      }
      await settle();
    },
  };
}

const OWNER = "owner-a";
const E: Fields = { title: "", text: "", url: null, in_chat: true, pinned: false };
const rowKeyOf = (id: string): string => `${outbox.CAPTURE_NOTES_PREFIX}meta:${id}`;
const rawRow = async (id: string): Promise<outbox.DeviceNote | undefined> =>
  (await get(rowKeyOf(id))) as outbox.DeviceNote | undefined;
const png = (n = 8): Blob => new Blob([new Uint8Array(n).fill(7)], { type: "image/png" });

describe("note engine (LUM-977 step 2b)", () => {
  let server: FakeCaptureServer;
  let tokens: AccessTokenStore;
  let client: ApiClient;
  let clock: ReturnType<typeof makeClock>;
  let online: boolean;
  let onlineListeners: Array<() => void>;
  let engines: NoteEngine[];
  const realBroadcast = (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel;

  beforeAll(() => {
    (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel = FakeChannel;
  });
  afterAll(() => {
    (globalThis as { BroadcastChannel?: unknown }).BroadcastChannel = realBroadcast;
  });

  beforeEach(async () => {
    outbox.__setCaptureOutboxBackendForTests(null);
    outbox.__resetCaptureNotesForTests();
    FakeChannel.buses = new Map();
    const all = await keys();
    const mine = all.filter((k) => typeof k === "string" && (k.startsWith("lumogis:capture-notes:") || k.startsWith("lumogis:capture-outbox:") || k.startsWith("lumogis:draft:")));
    if (mine.length) await delMany(mine);
    server = createFakeCaptureServer();
    tokens = new AccessTokenStore();
    tokens.set("tok");
    client = new ApiClient({ tokens, fetchImpl: server.fetch });
    client.setSessionUserId(OWNER);
    clock = makeClock();
    online = true;
    onlineListeners = [];
    engines = [];
    vi.mocked(requestCaptureSync).mockClear();
  });

  afterEach(async () => {
    for (const e of engines) e.dispose();
    await settle();
  });

  interface Made {
    engine: NoteEngine;
    deps: EngineDeps;
    acked: Array<{ serverId: string; sent: Partial<Fields>; attachments: outbox.DeviceAttachment[] }>;
    serverIds: string[];
    deleted: string[];
    syncCalls: number[];
    puts: Array<Record<string, unknown>>;
  }

  function make(
    o: {
      localId?: string;
      identity?: Partial<outbox.RowIdentity>;
      fields?: Fields;
      isNew?: boolean;
      mod?: OutboxModule;
      apiClient?: ApiClient;
      opts?: NoteEngineOptions;
      putOverride?: EngineDeps["store"]["put"];
    } = {},
  ): Made {
    const mod = o.mod ?? outbox;
    const c = o.apiClient ?? client;
    const localId = o.localId ?? "n1";
    const identity: outbox.RowIdentity = { origin: "new", base: null, sessionId: "sess-1", ...o.identity };
    const made: Made = { engine: undefined as unknown as NoteEngine, deps: undefined as unknown as EngineDeps, acked: [], serverIds: [], deleted: [], syncCalls: [], puts: [] };
    const deps: EngineDeps = {
      ownerId: OWNER,
      sessionUserId: () => c.getSessionUserId(),
      store: {
        put: o.putOverride ?? (async (id, patch, create) => {
          made.puts.push({ ...patch });
          return mod.putDeviceNote(id, OWNER, patch, create);
        }),
        addAttachment: (id, file, kind, mime, create) => mod.addDeviceAttachment(id, OWNER, file, kind, mime, create),
        removePendingAttachment: (id, aid) => mod.removePendingAttachment(id, OWNER, aid),
        markAttachmentRemoved: (id, aid) => mod.markAttachmentRemoved(id, OWNER, aid),
        get: (id) => mod.getDeviceNote(id, OWNER),
        removeIfClean: (id) => mod.removeIfClean(id, OWNER),
        removeNote: (id) => mod.removeDeviceNote(id, OWNER),
        removeRowsForServerId: (sid) => mod.removeRowsForServerId(sid, OWNER),
        forkAsNew: (id) => mod.forkAsNewNote(id, OWNER),
      },
      syncRow: async (id) => {
        made.syncCalls.push(clock.now());
        const r = await mod.syncDeviceNotes(c, OWNER, { onlyIds: [id], clock });
        return r.rows[id] ?? { kind: "skipped", reason: "missing" };
      },
      awaitIdle: (id) => mod.awaitRowIdle(id),
      registerOpenRow: (id) => mod.registerOpenRow(id),
      onRowChanged: (id, fn) =>
        mod.onDeviceNotesChanged((e) => {
          if (e.localId === id || e.localId === null) fn();
        }),
      server: {
        getNote: (sid, signal) => getCapture(c, sid, { signal }),
        deleteNote: (sid, signal) => c.delete(`/api/v1/captures/${encodeURIComponent(sid)}`, { signal }),
        deleteAttachment: (sid, aid) => deleteCaptureAttachment(c, sid, aid),
      },
      onAcked: (a) => made.acked.push(a),
      onServerId: (id) => made.serverIds.push(id),
      onDeleted: (id) => made.deleted.push(id),
      isOnline: () => online,
      onOnline: (fn) => {
        onlineListeners.push(fn);
        return () => {
          onlineListeners = onlineListeners.filter((x) => x !== fn);
        };
      },
      timers: { set: (fn, ms) => clock.setTimeout(fn, ms), clear: (h) => clock.clearTimeout(h), now: () => clock.now() },
    };
    made.deps = deps;
    made.engine = createNoteEngine({ localId, identity, fields: o.fields ?? E, isNew: o.isNew ?? true }, deps, o.opts);
    engines.push(made.engine);
    return made;
  }

  const goOnline = async (): Promise<void> => {
    online = true;
    for (const fn of [...onlineListeners]) fn();
    await settle();
  };
  const noteOf = (clientId = "n1") => server.noteByClientId(clientId);

  it("N1 three changes within 300 ms are one row write; one sync 1.5 s after the last change", async () => {
    const m = make();
    m.engine.change({ ...E, text: "a" });
    await clock.advance(100);
    m.engine.change({ ...E, text: "ab" });
    await clock.advance(100);
    m.engine.change({ ...E, text: "abc" });
    await clock.advance(299);
    expect(m.puts).toHaveLength(0);
    await clock.advance(1);
    await vi.waitFor(() => expect(m.puts).toHaveLength(1));
    expect(m.puts[0]).toEqual({ text: "abc" });
    await clock.advance(1199);
    expect(m.syncCalls).toHaveLength(0);
    await clock.advance(1);
    await vi.waitFor(() => expect(noteOf()?.text).toBe("abc"));
    expect(m.syncCalls).toHaveLength(1);
  });

  it("N2 continuous typing syncs at the 10 s max-wait", async () => {
    const m = make();
    const t0 = clock.now();
    let text = "";
    for (let i = 0; i < 60; i += 1) {
      text += "x";
      m.engine.change({ ...E, text });
      await clock.advance(200);
      if (i < 49) expect(m.syncCalls).toHaveLength(0);
    }
    await vi.waitFor(() => expect(m.syncCalls.length).toBeGreaterThan(0));
    expect(m.syncCalls[0]! - t0).toBe(10_000);
  });

  it("N3 a change during a sync is sent by a second sync after the first ends, never two at once", async () => {
    const m = make();
    const h = server.hold((q) => q.method === "PATCH");
    m.engine.change({ ...E, text: "a" });
    await clock.advance(1500);
    await h.reached;
    m.engine.change({ ...E, text: "ab" });
    await clock.advance(1500);
    expect(server.requests.filter((q) => q.method === "PATCH")).toHaveLength(1);
    expect(m.syncCalls).toHaveLength(1); // the second sync waits for the first to end
    h.release();
    await vi.waitFor(() => expect(noteOf()?.text).toBe("ab"));
    expect(m.syncCalls).toHaveLength(2);
    expect(server.requests.filter((q) => q.method === "PATCH")).toHaveLength(2);
    expect(server.maxOverlap()).toBe(1);
  });

  it("N4 an edit of one field of a server note sends only that field", async () => {
    server.seed({ id: "s1", title: "T", text: "body" });
    const base = { title: "T", text: "body", url: null, in_chat: true, pinned: false };
    const m = make({ localId: "edit-s1", identity: { origin: "edit", serverCaptureId: "s1", base }, fields: base, isNew: false });
    m.engine.change({ ...base, title: "T2" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(server.notes.get("s1")!.title).toBe("T2"));
    expect(server.requests.map((q) => q.method)).toEqual(["PATCH"]);
    expect(server.requests[0]!.bodyKeys).toEqual(["title"]);
  });

  it("N5 a new note with content: POST then PATCH, serverId set, saved, onAcked gets the sent fields", async () => {
    const m = make();
    m.engine.change({ ...E, text: "hello" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    expect(server.requests.map((q) => q.method)).toEqual(["POST", "PATCH"]);
    expect(m.engine.getState().serverId).toBe(noteOf()!.id);
    expect(m.serverIds).toEqual([noteOf()!.id]);
    expect(m.acked[0]).toMatchObject({ serverId: noteOf()!.id, sent: { text: "hello" } });
  });

  it("N6 type, reach saved, type again: the row is pending again and the second PATCH carries only the new text", async () => {
    const m = make();
    m.engine.change({ ...E, text: "First." });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    m.engine.change({ ...E, text: "First. Second." });
    await clock.advance(1500);
    await vi.waitFor(() => expect(noteOf()?.text).toBe("First. Second."));
    const patches = server.requests.filter((q) => q.method === "PATCH");
    expect(patches).toHaveLength(2);
    expect(patches[1]!.bodyKeys).toEqual(["text"]);
    expect(m.engine.getState().status).toBe("saved");
  });

  it("N7 a photo added after saved is stored, uploaded and the row clean again; onAcked lists it with its server id", async () => {
    const m = make();
    m.engine.change({ ...E, text: "hi" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    await m.engine.addAttachment(png(4), "image", "image/png");
    await vi.waitFor(() => expect(noteOf()!.attachments).toHaveLength(1));
    await vi.waitFor(async () => {
      const row = (await rawRow("n1"))!;
      expect(row.acked_rev).toBe(row.rev);
    });
    const last = m.acked.at(-1)!;
    expect(last.attachments.some((a) => a.state === "uploaded" && a.server_attachment_id)).toBe(true);
  });

  it("N8 a new note with no content: flush writes nothing and sends nothing; close('back') leaves no row", async () => {
    const m = make();
    expect(await m.engine.flush()).toBe("device");
    await m.engine.close("back");
    await settle();
    expect(server.requests).toHaveLength(0);
    expect(await rawRow("n1")).toBeUndefined();
  });

  it("N9 a photo on an empty new note: the row has it before any request; POST, no PATCH, upload", async () => {
    const m = make();
    await m.engine.addAttachment(png(4), "image", "image/png");
    await vi.waitFor(() => expect(noteOf()?.attachments).toHaveLength(1));
    expect(server.requests.map((q) => q.method)).toEqual(["POST", "POST"]);
    expect(server.requests[0]!.bodyKeys).toEqual(["client_id"]);
    expect(m.puts).toHaveLength(0);
  });

  it("N10 offline: changes go to the row, status on_device, no request; online sends once", async () => {
    online = false;
    const m = make();
    m.engine.change({ ...E, text: "offline words" });
    await clock.advance(2000);
    expect(m.engine.getState().status).toBe("on_device");
    expect(server.requests).toHaveLength(0);
    expect((await rawRow("n1"))!.fields.text).toBe("offline words");
    await goOnline();
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    expect(noteOf()?.text).toBe("offline words");
  });

  it("N11 a reachable-but-failing server is retried at 5 s, 15 s and 60 s without an online event", async () => {
    const m = make();
    server.failNext({ type: "network" }, 3);
    m.engine.change({ ...E, text: "retry" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.syncCalls).toHaveLength(1));
    expect(m.engine.getState().status).toBe("on_device");
    await clock.advance(5000);
    await vi.waitFor(() => expect(m.syncCalls).toHaveLength(2));
    await clock.advance(15_000);
    await vi.waitFor(() => expect(m.syncCalls).toHaveLength(3));
    expect(noteOf()).toBeUndefined();
    await clock.advance(60_000);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    expect(noteOf()?.text).toBe("retry");
  });

  it("N12 a 503 then success: on_device, then saved", async () => {
    const m = make();
    server.failNext({ type: "status", status: 503 }, 1, (q) => q.method === "PATCH");
    m.engine.change({ ...E, text: "x" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("on_device"));
    await clock.advance(5000);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
  });

  it("N13 a 404 means gone; saveAsNew moves the words and a pending photo to a new row", async () => {
    const m = make();
    m.engine.change({ ...E, text: "words" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    server.notes.delete(noteOf()!.id);
    await m.engine.addAttachment(png(4), "image", "image/png");
    await vi.waitFor(() => expect(m.engine.getState().gone).toBe(true));
    expect(m.engine.getState()).toMatchObject({ status: "error", error: GONE_COPY });
    expect(GONE_COPY).toContain("uploaded went with it");
    const newId = await m.engine.saveAsNew();
    expect(await rawRow("n1")).toBeUndefined();
    const fresh = (await rawRow(newId))!;
    expect(fresh).toMatchObject({ origin: "new", base: null });
    expect(fresh.fields.text).toBe("words");
    expect(fresh.attachments.filter((a) => a.state === "pending")).toHaveLength(1);
  });

  it("N14 flush resolves within its timeout while the server never answers; 'server' when in time; 'memory' when the row write fails", async () => {
    const m = make();
    server.failNext({ type: "hang" }, 1);
    m.engine.change({ ...E, text: "hang" });
    const p = m.engine.flush({ timeoutMs: 3000 });
    await settle();
    await clock.advance(3001);
    expect(await p).toBe("device");

    const m2 = make({ localId: "n2" });
    m2.engine.change({ ...E, text: "fine" });
    expect(await m2.engine.flush({ timeoutMs: 3000 })).toBe("server");

    const m3 = make({
      localId: "n3",
      putOverride: async () => {
        throw new outbox.CaptureOutboxError("idb_unavailable", "Could not save to local storage.");
      },
    });
    m3.engine.change({ ...E, text: "lost" });
    expect(await m3.engine.flush({ timeoutMs: 3000 })).toBe("memory");
    expect(m3.engine.getState().status).toBe("error");
    expect(m3.engine.getState().error).toContain("Let waiting notes upload");
  });

  it("N15 dispose cancels timers; a later change does nothing", async () => {
    const m = make();
    m.engine.change({ ...E, text: "a" });
    m.engine.dispose();
    m.engine.change({ ...E, text: "ab" });
    await clock.advance(5000);
    expect(server.requests).toHaveLength(0);
    expect(await rawRow("n1")).toBeUndefined();
  });

  it("N16 the response body is ignored for base: a server that trims the text causes no second PATCH", async () => {
    const m = make();
    m.engine.change({ ...E, text: "  padded  " });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    noteOf()!.text = "padded"; // the server trimmed it
    expect((await rawRow("n1"))!.base!.text).toBe("  padded  ");
    await m.engine.flush();
    await clock.advance(5000);
    expect(server.requests.filter((q) => q.method === "PATCH")).toHaveLength(1);
  });

  it("N17 a share seed is written at once: a row exists even if close('unmount') comes immediately", async () => {
    const m = make({ fields: { ...E, title: "Shared", text: "https://a.example/x" } });
    await m.engine.close("unmount");
    const row = (await rawRow("n1"))!;
    expect(row.fields).toMatchObject({ title: "Shared", text: "https://a.example/x" });
  });

  it("N18 a changed or ended session sends nothing, but the row is still written with the original owner", async () => {
    const m = make();
    client.setSessionUserId("someone-else");
    m.engine.change({ ...E, text: "mine" });
    await clock.advance(2000);
    expect(server.requests).toHaveLength(0);
    expect((await rawRow("n1"))!.owner_user_id).toBe(OWNER);
    expect(m.engine.getState().status).toBe("on_device");

    client.setSessionUserId(null);
    m.engine.change({ ...E, text: "mine, more" });
    await clock.advance(2000);
    expect(server.requests).toHaveLength(0);
    expect((await rawRow("n1"))!).toMatchObject({ owner_user_id: OWNER, fields: { text: "mine, more" } });
  });

  async function typedAndSynced(localId: string, text = "x"): Promise<Made> {
    const m = make({ localId });
    m.engine.change({ ...E, text });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    return m;
  }

  it("N19 an emptied, never-photographed note is removed on Back; a failed check or a 503 keeps the card", async () => {
    const m = await typedAndSynced("n1");
    m.engine.change({ ...E });
    await m.engine.close("back");
    await vi.waitFor(() => expect(server.requests.some((q) => q.method === "DELETE")).toBe(true));
    expect(server.notes.size).toBe(0);
    await vi.waitFor(async () => expect(await rawRow("n1")).toBeUndefined());

    const m2 = await typedAndSynced("n2");
    server.failNext({ type: "status", status: 500 }, 1, (q) => q.method === "GET");
    m2.engine.change({ ...E });
    const before = server.requests.filter((q) => q.method === "DELETE").length;
    await m2.engine.close("back");
    await settle();
    expect(server.requests.filter((q) => q.method === "DELETE")).toHaveLength(before);
    expect(noteOf("n2")).toBeDefined();

    const m3 = await typedAndSynced("n3");
    server.failNext({ type: "status", status: 503, body: { detail: { error: "note_delete_unavailable" } } }, 1, (q) => q.method === "DELETE");
    m3.engine.change({ ...E });
    await m3.engine.close("back");
    await vi.waitFor(() => expect(server.requests.filter((q) => q.method === "DELETE")).toHaveLength(before + 1));
    await clock.advance(120_000);
    expect(server.requests.filter((q) => q.method === "DELETE")).toHaveLength(before + 1);
    expect(noteOf("n3")).toBeDefined();
  });

  it("N20 a photo-only new note: no GET and no DELETE on Back; same for a voice-only note", async () => {
    for (const [id, kind, blob, mime] of [
      ["n1", "image", png(4), "image/png"],
      ["n2", "audio", new Blob([new Uint8Array(4)], { type: "audio/webm" }), "audio/webm"],
    ] as const) {
      const m = make({ localId: id });
      await m.engine.addAttachment(blob, kind, mime);
      await vi.waitFor(() => expect(noteOf(id)?.attachments).toHaveLength(1));
      await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
      server.requests.length = 0;
      await m.engine.close("back");
      await settle();
      expect(server.requests.filter((q) => q.method === "GET" || q.method === "DELETE")).toHaveLength(0);
      expect(noteOf(id)).toBeDefined();
    }
  });

  it("N21 a photo added and removed again in this session: Back sends no DELETE", async () => {
    online = false;
    const m = make();
    await m.engine.addAttachment(png(4), "image", "image/png");
    const aid = (await rawRow("n1"))!.attachments[0]!.local_attachment_id;
    await m.engine.removeAttachment(aid);
    expect((await rawRow("n1"))!.attachments).toHaveLength(0);
    online = true;
    await m.engine.close("back");
    await settle();
    expect(server.requests.filter((q) => q.method === "DELETE")).toHaveLength(0);
  });

  it("N22 an older note emptied is not deleted", async () => {
    server.seed({ id: "s1", title: "T", text: "body" });
    const base = { title: "T", text: "body", url: null, in_chat: true, pinned: false };
    const m = make({ localId: "edit-s1", identity: { origin: "edit", serverCaptureId: "s1", base }, fields: base, isNew: false });
    m.engine.change({ ...E });
    await m.engine.close("back");
    await settle();
    expect(server.requests.filter((q) => q.method === "DELETE" || q.method === "GET")).toHaveLength(0);
    expect(server.notes.get("s1")).toBeDefined();
  });

  it("N23 close('unmount') removes a clean new-note row (leaving a moved record, no request) and keeps a pending row", async () => {
    const m = await typedAndSynced("n1");
    const reqs = server.requests.length;
    await m.engine.close("unmount");
    expect(await rawRow("n1")).toBeUndefined();
    expect(await outbox.getMovedServerId("n1")).toBe(noteOf()!.id);
    expect(server.requests).toHaveLength(reqs);

    online = false;
    const m2 = make({ localId: "n2" });
    m2.engine.change({ ...E, text: "unsent" });
    await m2.engine.close("unmount");
    expect(await rawRow("n2")).toBeDefined();
    expect(requestCaptureSync).toHaveBeenCalled();
  });

  it("N24 a clean row purged under an open engine is recreated by the next change; the PATCH carries only the changed field", async () => {
    const m = await typedAndSynced("n1", "a");
    await outbox.purgeCleanRows();
    expect(await rawRow("n1")).toBeUndefined();
    m.engine.change({ ...E, text: "a", title: "T" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(noteOf()?.title).toBe("T"));
    const row = (await rawRow("n1"))!;
    expect(row).toMatchObject({ origin: "new", server_capture_id: noteOf()!.id });
    expect(server.requests.filter((q) => q.method === "POST" && q.path === "/api/v1/captures")).toHaveLength(1);
    expect(server.requests.at(-1)!.bodyKeys).toEqual(["title"]);
  });

  it("N25 delete awaits a send in flight, then DELETEs; a failed delete resumes and later typing is saved", async () => {
    const m = make();
    const h = server.hold((q) => q.method === "PATCH");
    m.engine.change({ ...E, text: "a" });
    await clock.advance(1500);
    await h.reached;
    const del = m.engine.deleteNote();
    await settle();
    expect(server.requests.some((q) => q.method === "DELETE")).toBe(false);
    h.release();
    expect(await del).toBe("deleted");
    const methods = server.requests.map((q) => q.method);
    expect(methods.at(-1)).toBe("DELETE");
    expect(methods.filter((x) => x === "PATCH")).toHaveLength(1);
    expect(m.deleted).toHaveLength(1);
    expect(await rawRow("n1")).toBeUndefined();

    for (const failure of [
      { type: "status", status: 503, body: { detail: { error: "note_delete_unavailable" } } },
      { type: "network" },
    ] as const) {
      const id = `n-${failure.type}`;
      const m2 = await typedAndSynced(id, "keep");
      server.failNext(failure, 1, (q) => q.method === "DELETE");
      const r = await m2.engine.deleteNote();
      expect(r).toMatchObject({ error: expect.any(String) });
      expect(m2.engine.getState().status).not.toBe("suspended");
      m2.engine.change({ ...E, text: "keep, and more" });
      await clock.advance(1500);
      await vi.waitFor(() => expect(noteOf(id)?.text).toBe("keep, and more"));
    }
  });

  it("N26 setInChat goes through the engine: the first PATCH carries it with the words; off, type, on ends on", async () => {
    const m = make();
    m.engine.change({ ...E, text: "private" });
    m.engine.setInChat(false);
    await vi.waitFor(() => expect(noteOf()?.in_chat).toBe(false));
    const patch = server.requests.find((q) => q.method === "PATCH")!;
    expect(patch.body).toEqual({ text: "private", in_chat: false });

    server.seed({ id: "s1", title: "T", text: "body" });
    const base = { title: "T", text: "body", url: null, in_chat: true, pinned: false };
    const m2 = make({ localId: "edit-s1", identity: { origin: "edit", serverCaptureId: "s1", base }, fields: base, isNew: false });
    m2.engine.setInChat(false);
    await vi.waitFor(() => expect(server.notes.get("s1")!.in_chat).toBe(false));
    m2.engine.change({ ...base, in_chat: false, text: "body 2" });
    m2.engine.setInChat(true);
    await vi.waitFor(() => expect(m2.engine.getState().status).toBe("saved"));
    await clock.advance(2000);
    expect(server.notes.get("s1")).toMatchObject({ in_chat: true, text: "body 2" });
  });

  it("N27 removing a pending photo whose upload is in flight waits for it, then deletes it on the server", async () => {
    const m = make();
    m.engine.change({ ...E, text: "t" });
    await m.engine.addAttachment(png(4), "image", "image/png");
    const aid = (await rawRow("n1"))!.attachments[0]!.local_attachment_id;
    const h = server.hold((q) => q.clientAttachmentId === aid);
    await h.reached;
    let removed = false;
    const removing = m.engine.removeAttachment(aid).then(() => {
      removed = true;
    });
    await settle();
    expect(removed).toBe(false); // it waits for the send that is uploading this photo
    h.release();
    await removing;
    const del = server.requests.filter((q) => q.method === "DELETE");
    expect(del).toHaveLength(1);
    expect(del[0]!.path).toMatch(/\/attachments\/att-/);
    expect(noteOf()!.attachments).toHaveLength(0);
    expect((await rawRow("n1"))!.attachments).toHaveLength(0);
  });

  it("N28 another tab's lease: on_device, retried after 5 s", async () => {
    const m = make();
    m.engine.change({ ...E, text: "x" });
    await clock.advance(400);
    await vi.waitFor(async () => expect(await rawRow("n1")).toBeDefined());
    const raw = (await rawRow("n1"))!;
    raw.status = "syncing";
    raw.sync_lease = { tab_id: "other-tab", until: clock.now() + 600_000 };
    await set(rowKeyOf("n1"), raw);
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.syncCalls).toHaveLength(1));
    expect(m.engine.getState().status).toBe("on_device");
    expect(server.requests).toHaveLength(0);
    const again = (await rawRow("n1"))!;
    delete again.sync_lease;
    again.status = "idle";
    await set(rowKeyOf("n1"), again);
    await clock.advance(5000);
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
  });

  it("N29 the hook's automatic runs send nothing for a row an open editor owns", async () => {
    const m = make();
    let text = "";
    for (let i = 1; i <= 60; i += 1) {
      text += "w";
      m.engine.change({ ...E, text });
      await clock.advance(200);
      // Typing never pauses 300 ms, so the row is only written by the 10 s sync; a run in between
      // finds it clean (or missing) and has nothing to send.
      if (i % 10 === 0) {
        const r = await outbox.syncDeviceNotes(client, OWNER, { clock });
        if (r.rows.n1) expect(r.rows.n1).toEqual({ kind: "skipped", reason: "open" });
      }
    }
    // Typing stops: the row is written 300 ms later and holds unsent words, 1.2 s before the engine sends them.
    await clock.advance(300);
    await vi.waitFor(async () => expect((await rawRow("n1"))!.fields.text).toBe(text));
    const auto = await outbox.syncDeviceNotes(client, OWNER, { clock });
    expect(auto.rows.n1).toEqual({ kind: "skipped", reason: "open" });
    await clock.advance(1200);
    await vi.waitFor(() => expect(noteOf()?.text).toBe(text));
    const patches = server.requests.filter((q) => q.method === "PATCH");
    expect(patches).toHaveLength(2);
    expect(m.syncCalls).toHaveLength(2);
  });

  it("N30 a row sent by another tab is adopted: the server id arrives, status saved, fields untouched", async () => {
    online = false;
    const m = make();
    m.engine.change({ ...E, text: "typed here" });
    await clock.advance(2000);
    await vi.waitFor(() => expect(m.engine.getState().rowWritten).toBe(true));
    vi.resetModules();
    const tabB: OutboxModule = await import("../../../src/pwa/captureOutbox");
    const rb = await tabB.syncDeviceNotes(client, OWNER, { clock });
    expect(rb.rows.n1).toMatchObject({ kind: "uploaded" });
    await vi.waitFor(() => expect(m.serverIds).toHaveLength(1));
    await vi.waitFor(() => expect(m.engine.getState()).toMatchObject({ serverId: noteOf()!.id, status: "saved" }));
    online = true;
    m.engine.change({ ...E, text: "typed here, more" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(noteOf()?.text).toBe("typed here, more"));
    expect(server.requests.filter((q) => q.method === "POST" && q.path === "/api/v1/captures")).toHaveLength(1);
  });

  it("N31 two engines on one edit row, in two tabs, keep each other's field", async () => {
    server.seed({ id: "s1", title: "", text: "orig" });
    const base = { ...E, text: "orig" };
    const identity = { origin: "edit" as const, serverCaptureId: "s1", base };
    online = false;
    const a = make({ localId: "edit-s1", identity, fields: base, isNew: false });
    vi.resetModules();
    const tabB: OutboxModule = await import("../../../src/pwa/captureOutbox");
    const b = make({ localId: "edit-s1", identity, fields: base, isNew: false, mod: tabB });
    a.engine.change({ ...base, title: "From A" });
    b.engine.change({ ...base, text: "From B" });
    await clock.advance(2000);
    await vi.waitFor(async () => {
      const r = (await rawRow("edit-s1"))!;
      expect(r.fields).toMatchObject({ title: "From A", text: "From B" });
    });
    online = true;
    await a.engine.flush();
    await b.engine.flush();
    expect(server.notes.get("s1")).toMatchObject({ title: "From A", text: "From B" });
  });

  it("N32 Back on an emptied note while the server hangs resolves within 3 s; the check gives up at 5 s with no DELETE", async () => {
    const m = await typedAndSynced("n1");
    m.engine.change({ ...E });
    server.failNext({ type: "hang" }, 10);
    const closing = m.engine.close("back");
    await settle();
    await clock.advance(3001);
    await closing;
    await clock.advance(5001);
    await settle();
    expect(server.requests.filter((q) => q.method === "DELETE")).toHaveLength(0);
    expect(await rawRow("n1")).toBeDefined();
    await clock.advance(40_000); // let the hung PATCH time out
  });

  it("N33 close('unmount') after close('back') makes no second flush and keeps the check; close('unmount') alone makes no request", async () => {
    const m = await typedAndSynced("n1");
    m.engine.change({ ...E });
    const first = m.engine.close("back");
    const second = m.engine.close("unmount");
    expect(second).toBe(first);
    await first;
    await vi.waitFor(() => expect(server.requests.some((q) => q.method === "DELETE")).toBe(true));
    expect(server.requests.filter((q) => q.method === "PATCH")).toHaveLength(2); // the save, then the emptying: one flush

    const m2 = make({ localId: "n2" });
    m2.engine.change({ ...E, text: "never sent" });
    const before = server.requests.length;
    await m2.engine.close("unmount");
    await settle();
    expect(server.requests).toHaveLength(before);
    expect((await rawRow("n2"))!.fields.text).toBe("never sent");
  });

  it("N34 a 415 on a photo leaves the engine saved, with the rejected item in the row", async () => {
    const m = make();
    m.engine.change({ ...E, text: "t" });
    server.failNext({ type: "status", status: 415, body: { detail: { error: "mime_type_not_allowed" } } }, 1, (q) => !!q.clientAttachmentId);
    await m.engine.addAttachment(png(4), "image", "image/png");
    await vi.waitFor(() => expect(m.engine.getState().status).toBe("saved"));
    expect(m.engine.getState().error).toBeUndefined();
    expect((await rawRow("n1"))!.attachments[0]!.state).toBe("rejected");
  });

  it("W16 a pin on a note with words is written to the row at once, then only the pin is sent", async () => {
    server.seed({ id: "s1", title: "T", text: "body" });
    const base = { title: "T", text: "body", url: null, in_chat: true, pinned: false };
    const m = make({ localId: "edit-s1", identity: { origin: "edit", serverCaptureId: "s1", base }, fields: base, isNew: false });
    online = false;
    m.engine.setPinned(true);
    await vi.waitFor(async () => expect((await rawRow("edit-s1"))?.fields.pinned).toBe(true)); // no timer ran
    await goOnline();
    await vi.waitFor(() => expect(server.notes.get("s1")!.pinned).toBe(true));
    expect(server.requests.map((q) => q.method)).toEqual(["PATCH"]);
    expect(server.requests[0]!.bodyKeys).toEqual(["pinned"]);
  });

  it("W16b a pin on an empty new note writes no row until there are words, which carry it", async () => {
    const m = make();
    m.engine.setPinned(true);
    await clock.advance(2000);
    expect(m.puts).toEqual([]);
    expect(await rawRow("n1")).toBeUndefined();

    m.engine.change({ ...E, pinned: true, text: "a" });
    await clock.advance(300);
    await vi.waitFor(async () => expect((await rawRow("n1"))?.fields).toMatchObject({ text: "a", pinned: true }));
    await clock.advance(1500);
    await vi.waitFor(() => expect(noteOf()?.pinned).toBe(true));
  });

  it("W16b a pinned empty new note closed empty leaves no row", async () => {
    const m = make();
    m.engine.setPinned(true);
    await m.engine.close("back");
    await settle();
    expect(await rawRow("n1")).toBeUndefined();
    expect(server.requests).toEqual([]);
  });

  it("a photo on a pinned empty new note carries the pin into the row", async () => {
    online = false;
    const m = make();
    m.engine.setPinned(true);
    await m.engine.addAttachment(png(), "image", "image/png");
    expect((await rawRow("n1"))?.fields.pinned).toBe(true);
  });

  it("held for sign-out: a `missing` answer writes no row; release sends the words again", async () => {
    const m = make();
    const real = m.deps.syncRow;
    let go: () => void = () => undefined;
    const gate = new Promise<void>((r) => (go = r));
    m.deps.syncRow = async (id) => {
      await gate;
      return real(id);
    };
    m.engine.change({ ...E, text: "a" });
    await clock.advance(300);
    await clock.advance(1200); // the send is on its way
    await m.engine.suspend();
    await outbox.discardOutboxItem("n1", OWNER);
    const puts = m.puts.length;
    go();
    await settle();
    expect(m.puts.length).toBe(puts);
    expect(await rawRow("n1")).toBeUndefined();

    m.engine.resume();
    await clock.advance(1500);
    await vi.waitFor(() => expect(noteOf()?.text).toBe("a"));
  });

  it("disposed: a write already queued does nothing, and no timer puts or sends", async () => {
    const m = make();
    m.engine.change({ ...E, text: "a" });
    await clock.advance(300);
    await outbox.discardOutboxItem("n1", OWNER);
    const puts = m.puts.length;
    let sends = 0;
    m.deps.syncRow = async () => {
      sends += 1;
      return { kind: "skipped", reason: "missing" };
    };
    // Disposed as the engine queues the write that would bring the row back.
    m.engine.subscribe(() => {
      if (m.engine.getState().status === "on_device") m.engine.dispose();
    });
    await clock.advance(1200);
    await clock.advance(120_000);
    expect(sends).toBe(1);
    expect(m.puts.length).toBe(puts);
    expect(await rawRow("n1")).toBeUndefined();
  });

  it("released after a discard began: a note deleted on the server, or never written and empty, gets no row", async () => {
    const empty = make({ localId: "n-empty" });
    await empty.engine.hold();
    empty.engine.resume({ rewrite: true });
    await clock.advance(1500);
    expect(await rawRow("n-empty")).toBeUndefined();

    const m = make();
    m.deps.syncRow = async () => ({ kind: "gone", serverId: "s1" });
    m.engine.change({ ...E, text: "a" });
    await clock.advance(1500);
    await vi.waitFor(() => expect(m.engine.getState().gone).toBe(true));
    await m.engine.hold();
    await outbox.discardOutboxItem("n1", OWNER);
    m.engine.resume({ rewrite: true });
    await clock.advance(1500);
    expect(await rawRow("n1")).toBeUndefined();
  });
});
