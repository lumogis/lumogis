// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the editor binds the note engine to (LUM-977 step 2b): the device-note store and upload
// protocol for this member, the capture API for this client, and the real clock.

import { useEffect, useState } from "react";

import { deleteCaptureAttachment, getCapture } from "../../api/captures";
import type { ApiClient } from "../../api/client";
import {
  addDeviceAttachment,
  awaitRowIdle,
  forkAsNewNote,
  getDeviceNote,
  markAttachmentRemoved,
  onDeviceNotesChanged,
  putDeviceNote,
  registerOpenRow,
  removeDeviceNote,
  removeIfClean,
  removePendingAttachment,
  removeRowsForServerId,
  syncDeviceNotes,
  type DeviceNote,
  type RowOutcome,
} from "../../pwa/captureOutbox";
import type { EngineDeps, NoteEngineOptions } from "./noteAutosave";

let engineOptions: NoteEngineOptions | undefined;

/** Test seam: shorter debounces, so a component test need not wait out 1.5 s per save. */
export function __setNoteEngineOptionsForTests(o: NoteEngineOptions | undefined): void {
  engineOptions = o;
}

let openTimeoutMs = 10_000;

/** Test seam: how long opening a server note waits for its fresh read (10 s). */
export function __setNoteOpenTimeoutForTests(ms: number | undefined): void {
  openTimeoutMs = ms ?? 10_000;
}

export function noteOpenTimeoutMs(): number {
  return openTimeoutMs;
}

/**
 * How long after typing stops the editor sends to the server. 1.5 s was the plan's first value; the
 * measured PATCH latency (p95 3.3 s private and 6.5 s shared for a 32 000-character note, 0.9 s and
 * 2.0 s for 2 000 characters, embedder on this CPU) was over the plan's 2 s limit, so it is 3 s.
 */
export const SYNC_DEBOUNCE_MS = 3000;

export function noteEngineOptions(): NoteEngineOptions {
  return engineOptions ?? { syncDebounceMs: SYNC_DEBOUNCE_MS };
}

export function useDeviceRow(localId: string, ownerId: string): DeviceNote | null {
  const [row, setRow] = useState<DeviceNote | null>(null);
  useEffect(() => {
    let alive = true;
    const read = async (): Promise<void> => {
      try {
        const r = await getDeviceNote(localId, ownerId);
        if (alive) setRow(r);
      } catch {
        /* the next change reads again */
      }
    };
    void read();
    const off = onDeviceNotesChanged((e) => {
      if (e.localId === localId || e.localId === null) void read();
    });
    return () => {
      alive = false;
      off();
    };
  }, [localId, ownerId]);
  return row;
}

/** The engine's collaborators, bound to this member and this client. */
export function buildEngineDeps(
  client: ApiClient,
  ownerId: string,
  cb: {
    onAcked: EngineDeps["onAcked"];
    onServerId: (id: string) => void;
    onDeleted: (id: string) => void;
  },
): EngineDeps {
  return {
    ownerId,
    sessionUserId: () => client.getSessionUserId(),
    store: {
      put: (id, patch, create) => putDeviceNote(id, ownerId, patch, create),
      addAttachment: (id, file, kind, mime, create) => addDeviceAttachment(id, ownerId, file, kind, mime, create),
      removePendingAttachment: (id, aid) => removePendingAttachment(id, ownerId, aid),
      markAttachmentRemoved: (id, aid) => markAttachmentRemoved(id, ownerId, aid),
      get: (id) => getDeviceNote(id, ownerId),
      removeIfClean: (id) => removeIfClean(id, ownerId),
      removeNote: (id) => removeDeviceNote(id, ownerId),
      removeRowsForServerId: (sid) => removeRowsForServerId(sid, ownerId),
      forkAsNew: (id) => forkAsNewNote(id, ownerId),
    },
    syncRow: async (id): Promise<RowOutcome> => {
      const r = await syncDeviceNotes(client, ownerId, { onlyIds: [id] });
      return r.rows[id] ?? { kind: "skipped", reason: "missing" };
    },
    awaitIdle: (id) => awaitRowIdle(id),
    registerOpenRow: (id) => registerOpenRow(id),
    onRowChanged: (id, fn) =>
      onDeviceNotesChanged((e) => {
        if (e.localId === id || e.localId === null) fn();
      }),
    server: {
      getNote: (sid, signal) => getCapture(client, sid, { signal }),
      deleteNote: (sid, signal) => client.delete(`/api/v1/captures/${encodeURIComponent(sid)}`, { signal }),
      deleteAttachment: (sid, aid) => deleteCaptureAttachment(client, sid, aid),
    },
    onAcked: cb.onAcked,
    onServerId: cb.onServerId,
    onDeleted: cb.onDeleted,
    isOnline: () => (typeof navigator === "undefined" ? true : navigator.onLine),
    onOnline: (fn) => {
      window.addEventListener("online", fn);
      // An unmount close can settle after the page (or a test's jsdom) is gone; no window, nothing to remove.
      return () => {
        if (typeof window !== "undefined") window.removeEventListener("online", fn);
      };
    },
    timers: {
      set: (fn, ms) => setTimeout(fn, ms),
      clear: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
      now: () => Date.now(),
    },
  };
}
