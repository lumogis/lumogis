// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The note engine (LUM-977 step 2b): one open note's words, kept in memory, written to the device
// row 300 ms after typing stops, and sent by the upload protocol 1.5 s after typing stops (or every
// 10 s during continuous typing). Free of React so Vitest can drive it with a manual clock.
//
// The engine never sends note content itself (P0): the device-note store owns unsent content and
// `syncRow` (the upload protocol) is the only sender. Fields on screen are never reseeded from the
// server while the engine lives (rule 4). Rules are numbered as in the plan's Data contracts.

import { useEffect, useState, useSyncExternalStore } from "react";

import { describeCaptureError } from "../../api/captures";
import type {
  DeviceAttachment,
  DeviceNote,
  DeviceNotePatch,
  NoteFields,
  RowIdentity,
  RowOutcome,
} from "../../pwa/captureOutbox";
import {
  CaptureOutboxError,
  cloneFields,
  EMPTY_FIELDS,
  NOTE_FIELD_KEYS,
  outboxErrorToMessage,
} from "../../pwa/captureOutbox";
import { requestCaptureSync } from "../../pwa/useCaptureOutboxAutoSync";

export type SaveStatus =
  | "idle" // nothing typed yet, or everything acknowledged by the server
  | "unsaved" // in memory only (inside the 300 ms local debounce)
  | "on_device" // in the row; not yet on the server (offline, waiting, retrying, or another tab is sending it)
  | "saving" // the upload protocol is sending this row
  | "saved" // the server acknowledged the row's content
  | "suspended" // a delete is in progress; inputs disabled
  | "error"; // a permanent failure; message in getState().error

export interface EngineDeps {
  ownerId: string;
  sessionUserId(): string | null;
  store: {
    put(localId: string, patch: DeviceNotePatch, create: RowIdentity): Promise<"ok" | "not_owner">;
    addAttachment(
      localId: string,
      file: Blob,
      kind: "image" | "audio",
      mime: string,
      create: RowIdentity,
    ): Promise<DeviceAttachment>;
    removePendingAttachment(localId: string, aid: string): Promise<"removed" | "uploaded" | "missing">;
    markAttachmentRemoved(localId: string, aid: string): Promise<void>;
    get(localId: string): Promise<DeviceNote | null>;
    removeIfClean(localId: string): Promise<boolean>;
    removeNote(localId: string): Promise<void>;
    removeRowsForServerId(serverId: string): Promise<void>;
    forkAsNew(localId: string): Promise<string>;
  };
  /** `syncDeviceNotes(client, ownerId, {onlyIds: [localId]}).rows[localId]`. */
  syncRow(localId: string): Promise<RowOutcome>;
  /** Resolves when no send of this row runs in this tab. */
  awaitIdle(localId: string): Promise<void>;
  /** This tab's auto-sync leaves the row to the engine while it is open. */
  registerOpenRow(localId: string): () => void;
  /** Store changes (this tab and BroadcastChannel) filtered to one row. */
  onRowChanged(localId: string, fn: () => void): () => void;
  server: {
    getNote(serverId: string, signal?: AbortSignal): Promise<{
      title?: string | null;
      text?: string | null;
      url?: string | null;
      attachments?: unknown[];
    }>;
    deleteNote(serverId: string, signal?: AbortSignal): Promise<void>;
    deleteAttachment(serverId: string, serverAttachmentId: string): Promise<void>;
  };
  onAcked(ack: {
    serverId: string;
    sent: Partial<NoteFields>;
    attachments: DeviceAttachment[];
    uploadedNow: number;
  }): void;
  onServerId(serverId: string): void;
  onDeleted(serverId: string): void;
  isOnline(): boolean;
  onOnline(fn: () => void): () => void;
  timers: { set(fn: () => void, ms: number): unknown; clear(h: unknown): void; now(): number };
}

export interface NoteEngineInit {
  localId: string;
  identity: RowIdentity;
  fields: NoteFields;
  /** A note opened new in this editor session (a share seed in `fields` counts as a change). */
  isNew: boolean;
}

export interface NoteEngineOptions {
  localDebounceMs?: number;
  syncDebounceMs?: number;
  syncMaxWaitMs?: number;
}

export interface NoteEngineState {
  status: SaveStatus;
  localId: string;
  serverId?: string;
  error?: string;
  gone?: boolean;
  /** True once this engine has written (or found) its row on the device. */
  rowWritten: boolean;
  /** The server could not take the row yet (offline, unreachable, busy): a retry is scheduled. */
  retrying?: boolean;
}

export interface NoteEngine {
  change(f: NoteFields): void;
  setInChat(on: boolean): void;
  setPinned(on: boolean): void;
  addAttachment(file: Blob, kind: "image" | "audio", mimeType: string): Promise<void>;
  removeAttachment(localAttachmentId: string): Promise<void>;
  saveAsNew(): Promise<string>;
  flush(opts?: { timeoutMs?: number }): Promise<"server" | "device" | "memory">;
  close(how: "back" | "unmount"): Promise<void>;
  /** `suspend` that waits for the writes to the device only, not for a running upload. */
  hold(): Promise<void>;
  suspend(): Promise<void>;
  /** `rewrite`: the row may have been deleted meanwhile, so every field is written again. */
  resume(opts?: { rewrite?: boolean }): void;
  deleteNote(): Promise<"deleted" | { error: string }>;
  getState(): NoteEngineState;
  subscribe(fn: () => void): () => void;
  dispose(): void;
}

export const GONE_COPY =
  "This note was deleted on another device. Its photos and recordings that were uploaded went with it.";
const STORAGE_HINT = " Let waiting notes upload, or remove some photos or recordings.";
const RETRY_MS = [5_000, 15_000, 60_000];
const CHECK_TIMEOUT_MS = 5_000;

function fieldsEmpty(f: NoteFields): boolean {
  return f.title === "" && f.text === "" && (f.url === null || f.url === "");
}

export function createNoteEngine(
  init: NoteEngineInit,
  deps: EngineDeps,
  opts: NoteEngineOptions = {},
): NoteEngine {
  const localDebounceMs = opts.localDebounceMs ?? 300;
  const syncDebounceMs = opts.syncDebounceMs ?? 1500;
  const syncMaxWaitMs = opts.syncMaxWaitMs ?? 10_000;

  const localId = init.localId;
  const identity: RowIdentity = { ...init.identity, base: init.identity.base ? cloneFields(init.identity.base) : null };
  let fields = cloneFields(init.fields);
  const dirty = new Set<keyof NoteFields>();

  let status: SaveStatus = "idle";
  let serverId: string | undefined = init.identity.serverCaptureId;
  let errorText: string | undefined;
  let gone = false;
  // A note opened from this device, not on the server yet, is in the store already.
  let rowWritten = !init.isNew && !init.identity.serverCaptureId;
  let suspended = false;
  let disposed = false;
  let attachmentAdded = false;
  let changeSeq = 0;
  let missingRetried = false;
  let retrying = false;

  let localTimer: unknown = null;
  let syncTimer: unknown = null;
  let maxWaitTimer: unknown = null;
  let retryTimer: unknown = null;
  let retryIdx = 0;
  let syncPromise: Promise<RowOutcome | null> | null = null;
  let syncAgain = false;
  let writeChain: Promise<unknown> = Promise.resolve();
  let closePromise: Promise<void> | null = null;

  const listeners = new Set<() => void>();
  let snapshot: NoteEngineState = { status, localId, rowWritten };

  const publish = (): void => {
    snapshot = { status, localId, serverId, error: errorText, gone: gone || undefined, rowWritten, retrying };
    for (const l of Array.from(listeners)) l();
  };
  const setStatus = (s: SaveStatus, err?: string): void => {
    status = s;
    errorText = err;
    publish();
  };

  const clearTimer = (h: unknown): void => {
    if (h !== null) deps.timers.clear(h);
  };
  const clearAllTimers = (): void => {
    clearTimer(localTimer);
    clearTimer(syncTimer);
    clearTimer(maxWaitTimer);
    clearTimer(retryTimer);
    localTimer = syncTimer = maxWaitTimer = retryTimer = null;
  };

  // Rule 0: registering and subscribing are the only effects of creating an engine.
  const releaseOpen = deps.registerOpenRow(localId);
  const offRow = deps.onRowChanged(localId, () => void adoptRow());
  const offOnline = deps.onOnline(() => {
    if (disposed || suspended || gone) return;
    retryIdx = 0;
    clearTimer(retryTimer);
    retryTimer = null;
    if (status === "on_device" || status === "unsaved") void runSync();
  });

  const ownerOk = (): boolean => deps.sessionUserId() === deps.ownerId;

  // --- rule 1: local first ---------------------------------------------------------------

  // A pin set on a new, still empty note waits in memory (no row for an empty note) and goes
  // into the row with the first words, photo or recording.
  const carryPin = (): void => {
    if (init.isNew && !rowWritten && fields.pinned) dirty.add("pinned");
  };

  function writeDirtyNow(forceAll = false): Promise<"ok" | "fail" | "not_owner"> {
    const run = async (): Promise<"ok" | "fail" | "not_owner"> => {
      // A write still queued would bring a discarded row back.
      if (disposed) return "ok";
      if (forceAll) for (const k of NOTE_FIELD_KEYS) dirty.add(k);
      if (dirty.size === 0) return "ok";
      carryPin();
      const patch: Record<string, unknown> = {};
      for (const k of dirty) patch[k] = fields[k];
      try {
        const r = await deps.store.put(localId, patch as DeviceNotePatch, identity);
        if (r === "not_owner") return "not_owner";
        if (!rowWritten) {
          rowWritten = true;
          publish();
        }
        for (const k of Object.keys(patch) as Array<keyof NoteFields>) {
          if (fields[k] === patch[k]) dirty.delete(k);
        }
        return "ok";
      } catch (e) {
        setStatus("error", `${outboxErrorToMessage(e)}${STORAGE_HINT}`);
        return "fail";
      }
    };
    const p = writeChain.then(run, run);
    writeChain = p;
    return p;
  }

  function scheduleLocalWrite(ms = localDebounceMs): void {
    clearTimer(localTimer);
    localTimer = deps.timers.set(() => {
      localTimer = null;
      void writeDirtyNow().then((r) => {
        if (r === "ok" && !disposed && (status === "unsaved" || status === "idle")) {
          if (dirty.size === 0) setStatus("on_device");
        }
      });
    }, ms);
  }

  function scheduleSync(): void {
    clearTimer(syncTimer);
    syncTimer = deps.timers.set(() => {
      syncTimer = null;
      clearTimer(maxWaitTimer);
      maxWaitTimer = null;
      void runSync();
    }, syncDebounceMs);
    if (maxWaitTimer === null) {
      maxWaitTimer = deps.timers.set(() => {
        maxWaitTimer = null;
        clearTimer(syncTimer);
        syncTimer = null;
        void runSync();
      }, syncMaxWaitMs);
    }
  }

  // --- rules 2 and 3: the protocol sends, the engine reports --------------------------------

  function retryLater(): void {
    clearTimer(retryTimer);
    const ms = RETRY_MS[Math.min(retryIdx, RETRY_MS.length - 1)]!;
    retryIdx += 1;
    retrying = true;
    retryTimer = deps.timers.set(() => {
      retryTimer = null;
      void runSync();
    }, ms);
  }

  function runSync(): Promise<RowOutcome | null> {
    if (disposed || suspended || gone) return Promise.resolve(null);
    if (syncPromise) {
      syncAgain = true;
      return syncPromise;
    }
    if (!deps.isOnline() || !ownerOk()) {
      if (status !== "error" && status !== "saved") setStatus("on_device");
      return Promise.resolve(null);
    }
    clearTimer(retryTimer);
    retryTimer = null;
    const seq0 = changeSeq;
    const p = (async (): Promise<RowOutcome | null> => {
      setStatus("saving");
      const w = await writeDirtyNow();
      if (w === "fail") return null;
      if (w === "not_owner") {
        setStatus("on_device");
        return null;
      }
      if (disposed || suspended) return null;
      if (!ownerOk()) {
        setStatus("on_device");
        return null;
      }
      let outcome: RowOutcome;
      try {
        outcome = await deps.syncRow(localId);
      } catch {
        if (!disposed) {
          setStatus("on_device");
          retryLater();
        }
        return null;
      }
      if (!disposed) handleOutcome(outcome, seq0);
      return outcome;
    })();
    syncPromise = p;
    void p.finally(() => {
      if (syncPromise === p) syncPromise = null;
      if (syncAgain && !disposed && !suspended) {
        syncAgain = false;
        void runSync();
      }
    });
    return p;
  }

  function learnServerId(id: string): void {
    if (!id || serverId === id) return;
    const first = serverId === undefined;
    serverId = id;
    identity.serverCaptureId = id;
    publish();
    if (first) deps.onServerId(id);
  }

  function handleOutcome(o: RowOutcome, seq0: number): void {
    const moreToSend = changeSeq !== seq0 || dirty.size > 0;
    switch (o.kind) {
      case "uploaded":
        learnServerId(o.serverId);
        identity.base = { ...(identity.base ?? cloneFields(EMPTY_FIELDS)), ...o.sent };
        retryIdx = 0;
        retrying = false;
        missingRetried = false;
        deps.onAcked({
          serverId: o.serverId,
          sent: o.sent,
          attachments: o.attachments,
          uploadedNow: o.uploadedNow,
        });
        setStatus(moreToSend ? "on_device" : "saved");
        break;
      case "clean":
        learnServerId(o.serverId);
        retryIdx = 0;
        retrying = false;
        setStatus(moreToSend ? "on_device" : "saved");
        break;
      case "pending":
        if (o.serverId) learnServerId(o.serverId);
        setStatus("on_device");
        if (o.reason === "changing") scheduleSync();
        else retryLater();
        break;
      case "skipped":
        if (o.reason === "busy" || o.reason === "backoff") {
          setStatus("on_device");
          retryLater();
        } else if (o.reason === "missing") {
          // While held for sign-out the row may be gone on purpose.
          if (!missingRetried && !suspended) {
            // The row was purged or discarded elsewhere: rewrite it from memory (rule 1), send once more.
            missingRetried = true;
            setStatus("on_device");
            void writeDirtyNow(true).then(() => runSync());
          } else {
            setStatus("on_device");
          }
        } else {
          setStatus("on_device");
        }
        break;
      case "failed":
        if (o.serverId) learnServerId(o.serverId);
        setStatus("error", o.message);
        break;
      case "gone":
        gone = true;
        if (o.serverId) learnServerId(o.serverId);
        setStatus("error", GONE_COPY);
        break;
      case "stopped":
        setStatus("on_device");
        break;
    }
  }

  // --- rule 10: a row sent by someone else --------------------------------------------------

  async function adoptRow(): Promise<void> {
    if (disposed) return;
    let row: DeviceNote | null;
    try {
      row = await deps.store.get(localId);
    } catch {
      return;
    }
    if (!row || disposed) return;
    if (row.server_capture_id) learnServerId(row.server_capture_id);
    if (row.base) identity.base = cloneFields(row.base);
    const clean =
      row.acked_rev === row.rev && !row.attachments.some((a) => a.state === "pending" || a.state === "rejected");
    if (clean && dirty.size === 0 && status === "on_device" && !syncPromise) setStatus("saved");
  }

  // --- the public surface ---------------------------------------------------------------------

  function change(f: NoteFields): void {
    if (disposed || suspended) return;
    let changed = false;
    for (const k of NOTE_FIELD_KEYS) {
      if (f[k] !== fields[k]) {
        dirty.add(k);
        changed = true;
      }
    }
    if (!changed) return;
    fields = cloneFields(f);
    changeSeq += 1;
    missingRetried = false;
    if (status === "error" && !gone) errorText = undefined;
    if (!gone) status = "unsaved";
    publish();
    scheduleLocalWrite();
    if (!gone) scheduleSync();
  }

  // A share seed (a new note opened with words in it) counts as a change and is written at once.
  if (init.isNew && !fieldsEmpty(fields)) {
    for (const k of NOTE_FIELD_KEYS) if (fields[k] !== EMPTY_FIELDS[k]) dirty.add(k);
    if (dirty.size > 0) {
      changeSeq += 1;
      status = "unsaved";
      snapshot = { status, localId, serverId, rowWritten };
      scheduleLocalWrite(0);
      scheduleSync();
    }
  }

  /** A switch (Use in chat, Pin) is written at once, not after the typing debounce. */
  function changeNow(next: NoteFields): void {
    change(next);
    clearTimer(localTimer);
    localTimer = null;
    clearTimer(syncTimer);
    syncTimer = null;
    // The row first (also offline, where `runSync` returns before it would write), then the server.
    void writeDirtyNow().then(() => runSync());
  }

  function setInChat(on: boolean): void {
    if (disposed || suspended) return;
    changeNow({ ...fields, in_chat: on });
  }

  function setPinned(on: boolean): void {
    if (disposed || suspended) return;
    if (init.isNew && !rowWritten && !serverId && fieldsEmpty(fields)) {
      fields = { ...fields, pinned: on };
      dirty.delete("pinned");
      return;
    }
    changeNow({ ...fields, pinned: on });
  }

  async function addAttachment(file: Blob, kind: "image" | "audio", mimeType: string): Promise<void> {
    if (disposed || suspended) return;
    // Words typed in the last 300 ms go to the row first, so the row exists with them.
    carryPin();
    await writeDirtyNow();
    await deps.store.addAttachment(localId, file, kind, mimeType, identity);
    rowWritten = true;
    attachmentAdded = true;
    publish();
    if (!gone) {
      status = status === "error" ? "on_device" : status === "saved" || status === "idle" ? "on_device" : status;
      errorText = undefined;
      publish();
      void runSync();
    }
  }

  async function removeAttachment(aid: string): Promise<void> {
    if (disposed) return;
    await deps.awaitIdle(localId);
    const r = await deps.store.removePendingAttachment(localId, aid);
    if (r === "removed") {
      if (!gone) {
        if (status === "saved" || status === "idle") setStatus("on_device");
        scheduleSync();
      }
      return;
    }
    if (r === "missing") return;
    // "uploaded": it is on the server, so the delete goes there (online only), then the row forgets it.
    const row = await deps.store.get(localId);
    const item = row?.attachments.find((a) => a.local_attachment_id === aid);
    const sid = serverId ?? row?.server_capture_id;
    if (!item?.server_attachment_id || !sid) return;
    if (!deps.isOnline()) throw new CaptureOutboxError("offline", "Needs a connection.");
    if (!ownerOk()) throw new CaptureOutboxError("not_owner", "Sign in again to remove this.");
    try {
      await deps.server.deleteAttachment(sid, item.server_attachment_id);
    } catch (e) {
      if ((e as { status?: number } | null)?.status !== 404) throw e;
    }
    await deps.store.markAttachmentRemoved(localId, aid);
  }

  async function saveAsNew(): Promise<string> {
    clearAllTimers();
    await writeChain;
    const newId = await deps.store.forkAsNew(localId);
    dispose();
    return newId;
  }

  async function flush(o: { timeoutMs?: number } = {}): Promise<"server" | "device" | "memory"> {
    const timeoutMs = o.timeoutMs ?? 3000;
    let deviceReached = false;
    const work = (async (): Promise<"server" | "device" | "memory"> => {
      clearTimer(localTimer);
      localTimer = null;
      const w = await writeDirtyNow();
      if (w === "fail") return "memory";
      deviceReached = true;
      if (disposed || suspended || gone || !deps.isOnline() || !ownerOk()) return "device";
      if (!rowWritten && fieldsEmpty(fields) && !attachmentAdded && !serverId) return "device";
      const outcome = await runSync();
      return outcome && (outcome.kind === "uploaded" || outcome.kind === "clean") ? "server" : "device";
    })();
    let timer: unknown = null;
    const timeout = new Promise<"device" | "memory">((resolve) => {
      timer = deps.timers.set(() => resolve(deviceReached ? "device" : "memory"), timeoutMs);
    });
    try {
      return await Promise.race([work, timeout]);
    } finally {
      clearTimer(timer);
    }
  }

  /** P7: remove a new note that was emptied and never had a photo or recording (Back only). */
  async function emptyNoteCheck(): Promise<void> {
    const row = await deps.store.get(localId).catch(() => null);
    const addedHere = attachmentAdded || row?.attachment_added_in_session === identity.sessionId;
    const createdHere = init.isNew && identity.origin === "new" && (!row || row.created_in_session === identity.sessionId);
    if (!createdHere || addedHere || !fieldsEmpty(fields) || row?.attachments.length) {
      await settleRow();
      return;
    }
    const sid = serverId ?? row?.server_capture_id;
    if (!sid) {
      await deps.store.removeNote(localId);
      return;
    }
    const withTimeout = async <T>(fn: (signal: AbortSignal) => Promise<T>): Promise<T> => {
      const ctrl = new AbortController();
      const h = deps.timers.set(() => ctrl.abort(), CHECK_TIMEOUT_MS);
      try {
        return await fn(ctrl.signal);
      } finally {
        deps.timers.clear(h);
      }
    };
    try {
      if (!ownerOk()) throw new Error("not the owner");
      const detail = await withTimeout((signal) => deps.server.getNote(sid, signal));
      const empty = !detail.title && !detail.text && !detail.url && (detail.attachments?.length ?? 0) === 0;
      if (!empty) {
        await settleRow();
        return;
      }
      await deps.store.removeNote(localId);
      if (!ownerOk()) return;
      await withTimeout((signal) => deps.server.deleteNote(sid, signal));
    } catch {
      /* any doubt keeps the empty card; nothing is retried */
      await settleRow().catch(() => undefined);
    }
  }

  async function settleRow(): Promise<void> {
    const removed = await deps.store.removeIfClean(localId);
    if (removed) return;
    const row = await deps.store.get(localId);
    if (row) requestCaptureSync();
  }

  function close(how: "back" | "unmount"): Promise<void> {
    if (closePromise) {
      if (how === "unmount") releaseSubscriptions();
      return closePromise;
    }
    clearAllTimers();
    if (how === "back") {
      closePromise = (async () => {
        await flush({ timeoutMs: 3000 });
        // The rest runs detached: it is not cancelled by `dispose` and touches no React state.
        void emptyNoteCheck().catch(() => undefined);
      })();
    } else {
      closePromise = (async () => {
        await writeDirtyNow();
        await settleRow().catch(() => undefined);
        releaseSubscriptions();
      })();
    }
    return closePromise;
  }

  /** No new writes or sends from here on. */
  function stop(): void {
    clearAllTimers();
    suspended = true;
    setStatus("suspended");
  }

  async function hold(): Promise<void> {
    stop();
    await writeChain;
  }

  async function suspend(): Promise<void> {
    stop();
    await deps.awaitIdle(localId);
    await writeChain;
  }

  function resume(opts: { rewrite?: boolean } = {}): void {
    if (disposed || !suspended) return;
    suspended = false;
    // A note that was never written and is empty gets no row, here or by a send that finds none.
    const nothing = !rowWritten && fieldsEmpty(fields);
    // Not for a note deleted on the server.
    if (opts.rewrite && !gone && !nothing) {
      // An upload from before the discard would take the new row for its own and mark it as sent.
      writeChain = writeChain.then(() => deps.awaitIdle(localId));
      for (const k of NOTE_FIELD_KEYS) dirty.add(k);
    }
    if (dirty.size > 0) {
      setStatus("unsaved");
      scheduleLocalWrite();
    } else {
      setStatus(rowWritten ? "on_device" : "idle");
    }
    if (!nothing) scheduleSync();
  }

  async function deleteNote(): Promise<"deleted" | { error: string }> {
    await suspend();
    const row = await deps.store.get(localId).catch(() => null);
    const sid = serverId ?? row?.server_capture_id;
    if (!sid) {
      await deps.store.removeNote(localId);
      dispose();
      return "deleted";
    }
    try {
      if (!ownerOk()) throw new Error("Sign in again to delete this note.");
      await deps.server.deleteNote(sid);
    } catch (e) {
      resume();
      return { error: describeCaptureError(e, "delete this note").message };
    }
    await deps.store.removeRowsForServerId(sid).catch(() => undefined);
    await deps.store.removeNote(localId).catch(() => undefined);
    deps.onDeleted(sid);
    dispose();
    return "deleted";
  }

  function releaseSubscriptions(): void {
    offRow();
    offOnline();
    releaseOpen();
  }

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    clearAllTimers();
    // Nothing typed before now is written after it (a deleted or discarded note stays gone).
    dirty.clear();
    releaseSubscriptions();
    listeners.clear();
  }

  return {
    change,
    setInChat,
    setPinned,
    addAttachment,
    removeAttachment,
    saveAsNew,
    flush,
    close,
    hold,
    suspend,
    resume,
    deleteNote,
    getState: () => snapshot,
    subscribe: (fn) => {
      listeners.add(fn);
      return () => {
        listeners.delete(fn);
      };
    },
    dispose,
  };
}

/** The open engines by local id, so that sign-out can stop them before it discards their rows. */
const openEngines = new Map<string, NoteEngine>();
/** A note that does not come to rest must not block signing out. */
const HOLD_TIMEOUT_MS = 2000;

/** Hold the open engines of these rows. `drop` ends them for good, `release` lets them go on. */
export async function holdOpenNotes(
  ids: readonly string[],
): Promise<{ drop(): void; release(opts?: { rewrite?: boolean }): void }> {
  const held = ids.flatMap((id) => openEngines.get(id) ?? []);
  let timer: ReturnType<typeof setTimeout> | undefined;
  await Promise.race([
    Promise.allSettled(held.map((e) => e.hold())),
    new Promise<void>((resolve) => {
      timer = setTimeout(resolve, HOLD_TIMEOUT_MS);
    }),
  ]);
  clearTimeout(timer);
  return {
    drop: () => held.forEach((e) => e.dispose()),
    release: (opts) => held.forEach((e) => e.resume(opts)),
  };
}

/**
 * The engine for one editor, created in an effect and disposed in its cleanup (StrictMode's
 * mount, unmount, mount leaves one row: the first write of a share seed is an idempotent put).
 * Not mounted anywhere until Pass C's editor.
 */
export function useNoteAutosave(
  make: () => { init: NoteEngineInit; deps: EngineDeps; opts?: NoteEngineOptions },
  key: string,
): { engine: NoteEngine | null; state: NoteEngineState | null } {
  const [engine, setEngine] = useState<NoteEngine | null>(null);
  useEffect(() => {
    const { init, deps, opts } = make();
    const e = createNoteEngine(init, deps, opts);
    openEngines.set(init.localId, e);
    setEngine(e);
    return () => {
      if (openEngines.get(init.localId) === e) openEngines.delete(init.localId);
      void e.close("unmount").then(() => e.dispose());
    };
    // `key` is the engine's identity (the editor session's local id).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  const state = useSyncExternalStore(
    (fn) => (engine ? engine.subscribe(fn) : () => undefined),
    () => (engine ? engine.getState() : null),
  );
  return { engine, state };
}
