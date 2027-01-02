// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The page's half of an Android share (LUM-978). What the service worker kept on this device
// becomes a note only when the member says so (`features/capture/ShareReview.tsx`): any website can
// post to the share address, and nothing in the request tells it from a real share.
//
// Whose share it is: the member signed in when it arrived. One that arrived while nobody was signed
// in is offered to whoever signs in. Another member's share is never shown.

import { useEffect } from "react";

import { useAuth } from "../auth/AuthProvider";
import { notifyInfo } from "../copy/feedback";
import { shareSeed } from "../features/capture/sharePrefill";
import { getDeviceNote, getMovedServerId, importSharedNote } from "./captureOutbox";
import { deleteShare, listShareIds, readShare, setShareOwner, type SharedPhoto, type StoredShare } from "./shareInbox";

export interface WaitingShare {
  id: string;
  title: string;
  text: string;
  photos: SharedPhoto[];
}

export function refusedPhotosCopy(n: number): string {
  const photos = n === 1 ? "1 photo wasn't" : `${n} photos weren't`;
  return `${photos} added. Notes take JPEG, PNG and WebP photos up to 10 MB each, while this device has room.`;
}

function wordsOf(share: StoredShare): { title: string; text: string } | null {
  return shareSeed(new URLSearchParams({ title: share.title, text: share.text, url: share.url }));
}

function mayTake(share: StoredShare, ownerId: string): boolean {
  return share.owner_user_id === undefined || share.owner_user_id === ownerId;
}

/** The shares this member can save, oldest first. One with nothing a note can hold is removed. */
export async function listWaitingShares(ownerId: string): Promise<WaitingShare[]> {
  const found: Array<WaitingShare & { at: string }> = [];
  for (const id of await listShareIds()) {
    const share = await readShare(id);
    if (!share || !mayTake(share, ownerId)) continue;
    const words = wordsOf(share);
    if (!words && share.photos.length === 0) {
      await deleteShare(id);
      if (share.refused > 0) notifyInfo(refusedPhotosCopy(share.refused));
      continue;
    }
    found.push({ id, title: words?.title ?? "", text: words?.text ?? "", photos: share.photos, at: share.created_at });
  }
  return found.sort((a, b) => a.at.localeCompare(b.at));
}

/**
 * The member said yes: the share becomes their note, with the share's id as its id on this device.
 * `"no_room"`: only photos, and none fits on this device now; the share still waits.
 * `"gone"`: there is no share and no note, for example because another tab discarded it.
 */
export async function saveShare(id: string, ownerId: string): Promise<"saved" | "no_room" | "gone"> {
  const share = await readShare(id);
  if (!share || !mayTake(share, ownerId)) return (await whereIsShare(id, ownerId)) === "note" ? "saved" : "gone";
  const { taken, noRoom } = await importSharedNote(id, ownerId, wordsOf(share), share.photos);
  const refused = share.refused + noRoom;
  if (taken && refused > 0) notifyInfo(refusedPhotosCopy(refused));
  if (taken) return "saved";
  // Another tab was first, or nothing fitted.
  const where = await whereIsShare(id, ownerId);
  if (where === "note") return "saved";
  return noRoom > 0 && where !== "missing" ? "no_room" : "gone";
}

/** Why the share in the address is not among the waiting ones. */
export async function whereIsShare(id: string, ownerId: string): Promise<"note" | "someone_else" | "missing"> {
  if ((await getDeviceNote(id, ownerId)) || (await getMovedServerId(id))) return "note";
  return (await readShare(id)) ? "someone_else" : "missing";
}

/** Mounted once in the signed-in shell. */
export function useReceiveShares(): void {
  const { user, status } = useAuth();
  const owner = status === "authenticated" ? (user?.id ?? null) : null;
  useEffect(() => {
    if (!owner) return;
    void setShareOwner(owner).catch(() => undefined);
    if (window.location.pathname === "/capture") return; // the notes page asks by itself
    void listWaitingShares(owner)
      .then((waiting) => {
        if (waiting.length > 0) notifyInfo("Something shared to Lumogis is waiting on this device. Open Notes to save it.");
      })
      .catch(() => undefined);
  }, [owner]);
}
