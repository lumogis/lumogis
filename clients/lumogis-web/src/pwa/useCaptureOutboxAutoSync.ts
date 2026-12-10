// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Auto-upload of waiting notes (LUM-977 step 2b, P9). Mounted once in the signed-in shell, it asks
// the upload protocol to send this member's notes: on sign-in, when the browser comes back online,
// when the app comes back to the front, 2 s after a change made in this tab that leaves a note
// waiting, and on a 60 s timer while notes wait. It never runs from a service worker or Background
// Sync, and it skips every note an editor in this tab has open (the editor sends its own).
//
// Backoff: a run that ends because the connection failed schedules the next at 30 s, doubling to 15
// min; `online` or a success resets it. One run per member per tab at a time.

import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import type { ApiClient } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { NOTES_LIST_KEY, writeAckToCaches } from "../features/capture/useNotesList";
import {
  BACKOFF_FIRST_MS,
  BACKOFF_MAX_MS,
  hasDeviceNotesWaiting,
  onCaptureNotesModuleReset,
  onDeviceNotesChanged,
  syncDeviceNotes,
} from "./captureOutbox";

const TICK_MS = 60_000;
const CHANGE_DELAY_MS = 2_000;

interface Mounted {
  owner: string;
  run(): Promise<void>;
}

// Module state (reset at sign-out by a step in `auth/clientStateBoundary.ts`).
let mounted: Mounted | null = null;
let runs = new Map<string, Promise<void>>();
let backoffMs = 0;
let backoffUntil = 0;
let backoffTimer: ReturnType<typeof setTimeout> | null = null;
// Bumped at every reset, so a run that started for the previous member and ends after sign-out
// cannot set a backoff that would hold up the next member's first run.
let epoch = 0;

function resetAutoSyncState(): void {
  epoch += 1;
  runs = new Map();
  backoffMs = 0;
  backoffUntil = 0;
  if (backoffTimer !== null) clearTimeout(backoffTimer);
  backoffTimer = null;
}
onCaptureNotesModuleReset(resetAutoSyncState);

/** Ask the mounted hook to run now (the editor calls this when it closes with a note waiting). */
export function requestCaptureSync(): void {
  void mounted?.run();
}

function onlineNow(): boolean {
  return typeof navigator === "undefined" ? true : navigator.onLine;
}

function runFor(client: ApiClient, owner: string, qc: QueryClient, force: boolean): Promise<void> {
  const active = runs.get(owner);
  if (active) return active;
  if (!onlineNow()) return Promise.resolve();
  if (!force && Date.now() < backoffUntil) return Promise.resolve();
  const startedIn = epoch;
  const p = (async () => {
    try {
      const result = await syncDeviceNotes(client, owner);
      if (startedIn !== epoch) return;
      let created = false;
      for (const outcome of Object.values(result.rows)) {
        if (outcome.kind !== "uploaded") continue;
        writeAckToCaches(qc, {
          serverId: outcome.serverId,
          sent: outcome.sent,
          attachments: outcome.attachments,
          uploadedNow: outcome.uploadedNow,
        });
        if (outcome.created) created = true;
      }
      if (created) void qc.invalidateQueries({ queryKey: NOTES_LIST_KEY });
      if (result.unreachable) {
        backoffMs = backoffMs === 0 ? BACKOFF_FIRST_MS : Math.min(backoffMs * 2, BACKOFF_MAX_MS);
        backoffUntil = Date.now() + backoffMs;
        if (backoffTimer !== null) clearTimeout(backoffTimer);
        backoffTimer = setTimeout(() => {
          backoffTimer = null;
          void runFor(client, owner, qc, true);
        }, backoffMs);
      } else {
        backoffMs = 0;
        backoffUntil = 0;
      }
    } catch {
      /* the next trigger tries again */
    }
  })();
  runs.set(owner, p);
  void p.finally(() => {
    if (runs.get(owner) === p) runs.delete(owner);
  });
  return p;
}

export function useCaptureOutboxAutoSync(): void {
  const { client, user, status } = useAuth();
  const qc = useQueryClient();
  const owner = status === "authenticated" ? (user?.id ?? null) : null;

  useEffect(() => {
    if (!owner) return;
    const run = (force = false): Promise<void> => runFor(client, owner, qc, force);
    mounted = { owner, run: () => run(true) };

    const onOnline = (): void => {
      backoffMs = 0;
      backoffUntil = 0;
      if (backoffTimer !== null) clearTimeout(backoffTimer);
      backoffTimer = null;
      void run(true);
    };
    const onVisible = (): void => {
      if (document.visibilityState === "visible") void run();
    };
    const ifWaiting = (): void => {
      if (runs.has(owner) || !onlineNow()) return;
      void hasDeviceNotesWaiting(owner).then((waiting) => {
        if (waiting) void run();
      });
    };

    let changeTimer: ReturnType<typeof setTimeout> | null = null;
    const offChange = onDeviceNotesChanged((e) => {
      // Only a change made in this tab counts: another tab's message just refreshes lists.
      // A change made while a run is going is left to the next trigger (the 60 s tick at the
      // latest): the rows written then are mostly the open editor's, which sends its own.
      if (!e.local || runs.has(owner) || changeTimer !== null) return;
      changeTimer = setTimeout(() => {
        changeTimer = null;
        ifWaiting();
      }, CHANGE_DELAY_MS);
    });
    const tick = setInterval(ifWaiting, TICK_MS);

    window.addEventListener("online", onOnline);
    document.addEventListener("visibilitychange", onVisible);
    void run();

    return () => {
      window.removeEventListener("online", onOnline);
      document.removeEventListener("visibilitychange", onVisible);
      clearInterval(tick);
      if (changeTimer !== null) clearTimeout(changeTimer);
      offChange();
      if (mounted?.owner === owner) mounted = null;
    };
  }, [client, owner, qc]);
}
