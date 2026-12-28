// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Sign-out with notes that never reached the server (LUM-933). Those rows survive sign-out (they
// can be the only copy, ADR 242), so on a shared device the member is told how many there are and
// picks: sync them, keep them here, or discard them. With nothing waiting, sign-out is immediate.
//
// Only the "Sign out" buttons ask. A password change and "Sign out everywhere" have already ended
// the session on the server when they call `logout()`, so nothing could be synced there.

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useRef, useState, type ReactNode } from "react";

import { useAuth } from "../../auth/AuthProvider";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../components/ui/alert-dialog";
import { Button } from "../../components/ui/button";
import { discardOutboxItem, listDeviceNotes, syncDeviceNotes } from "../../pwa/captureOutbox";
import { NOTES_LIST_KEY } from "../capture/useNotesList";
import { SignOutRequestContext } from "./signOutRequest";

/** A browser store that does not answer must not block signing out. */
const LIST_TIMEOUT_MS = 2000;

async function waitingIds(ownerId: string): Promise<string[]> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const rows = await Promise.race([
      listDeviceNotes(ownerId),
      new Promise<never[]>((resolve) => {
        timer = setTimeout(() => resolve([]), LIST_TIMEOUT_MS);
      }),
    ]);
    return rows.map((r) => r.local_capture_id);
  } catch {
    return [];
  } finally {
    clearTimeout(timer);
  }
}

async function discardAll(ids: readonly string[], ownerId: string): Promise<boolean> {
  const results = await Promise.allSettled(ids.map((id) => discardOutboxItem(id, ownerId)));
  return results.every((r) => r.status === "fulfilled");
}

export function SignOutGuard({ children }: { children: ReactNode }): JSX.Element {
  const { client, user, logout } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [ids, setIds] = useState<string[]>([]);
  const [busy, setBusy] = useState<"sync" | "discard" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // Cancel during a sync: the upload may finish, but it no longer signs the member out.
  const run = useRef(0);
  const ownerId = user?.id ?? null;

  const request = useCallback((): void => {
    void (async () => {
      const waiting = ownerId === null ? [] : await waitingIds(ownerId);
      if (waiting.length === 0) {
        await logout();
        return;
      }
      setIds(waiting);
      setProblem(null);
      setBusy(null);
      setOpen(true);
    })();
  }, [ownerId, logout]);

  const close = (): void => {
    run.current += 1;
    setOpen(false);
    setBusy(null);
  };

  const keep = (): void => {
    close();
    void logout();
  };

  const sync = async (): Promise<void> => {
    if (ownerId === null) return;
    const mine = ++run.current;
    setBusy("sync");
    setProblem(null);
    try {
      await syncDeviceNotes(client, ownerId, { onlyIds: ids });
    } catch {
      /* the list below says what is still waiting */
    }
    void qc.invalidateQueries({ queryKey: NOTES_LIST_KEY });
    let left: string[];
    try {
      left = (await listDeviceNotes(ownerId)).map((r) => r.local_capture_id);
    } catch {
      left = ids;
    }
    if (mine !== run.current) return;
    if (left.length === 0) {
      keep();
      return;
    }
    setIds(left);
    setBusy(null);
    setProblem(
      left.length === 1
        ? "One note couldn't be synced. Check the connection and try again, or choose what to do with it."
        : `${left.length} notes couldn't be synced. Check the connection and try again, or choose what to do with them.`,
    );
  };

  const discard = async (): Promise<void> => {
    if (ownerId === null) return;
    const mine = ++run.current;
    setBusy("discard");
    setProblem(null);
    const ok = await discardAll(ids, ownerId);
    if (mine !== run.current) return;
    if (!ok) {
      setBusy(null);
      setProblem("Lumogis couldn't discard everything on this device. Try again.");
      return;
    }
    close();
    await logout();
    // A note open in the editor saves its last words as the page closes; discard those too.
    await discardAll(ids, ownerId);
  };

  const one = ids.length === 1;
  return (
    <SignOutRequestContext.Provider value={request}>
      {children}
      <AlertDialog open={open} onOpenChange={(next) => (next ? undefined : close())}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {one ? "1 note isn't synced yet" : `${ids.length} notes aren't synced yet`}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {one ? "It has" : "They have"} words, photos or recordings that are only on this device. If you keep{" "}
              {one ? "it" : "them"}, {one ? "it stays" : "they stay"} in this browser and{" "}
              {one ? "syncs" : "sync"} when you sign in here again. Discarding can't be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          {problem ? (
            <p role="alert" className="m-0 text-sm text-destructive">
              {problem}
            </p>
          ) : null}
          <AlertDialogFooter className="sm:flex-wrap">
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <Button type="button" variant="destructive" disabled={busy !== null} onClick={() => void discard()}>
              {busy === "discard" ? "Discarding…" : "Discard and sign out"}
            </Button>
            <Button type="button" variant="outline" disabled={busy !== null} onClick={keep}>
              Keep and sign out
            </Button>
            <Button type="button" disabled={busy !== null} onClick={() => void sync()}>
              {busy === "sync" ? "Syncing…" : "Sync and sign out"}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </SignOutRequestContext.Provider>
  );
}
