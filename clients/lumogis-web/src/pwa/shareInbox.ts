// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Shares waiting to become notes (LUM-978). Android sends a share as a form POST that only the
// service worker can read, and the worker does not know who is signed in. So the worker puts the
// share here (`swShare.ts`), and the signed-in page asks before making a note of it (`receiveShares.ts`).
//
// Bundled into the service worker: import nothing here but idb-keyval and plain helpers.

import { del, get, keys, set } from "idb-keyval";

import { randomUuid } from "../util/uuid";

const SHARE_PREFIX = "lumogis:share-inbox:";
/** The signed-in member, for the worker to stamp on a share. Removed at sign-out. User id only. */
const SHARE_OWNER_KEY = "lumogis:share-owner";

/** Same list and limit as a photo added in the editor (`features/capture/noteMedia.ts`). */
const PHOTO_TYPES: ReadonlySet<string> = new Set(["image/jpeg", "image/png", "image/webp"]);
const MAX_PHOTO_BYTES = 10 * 1024 * 1024;

export interface SharedPhoto {
  buffer: ArrayBuffer;
  type: string;
}

export interface StoredShare {
  title: string;
  text: string;
  url: string;
  photos: SharedPhoto[];
  /** Files left out: not a photo type notes take, empty, or over 10 MB. */
  refused: number;
  /** Absent when nobody was signed in on this device. */
  owner_user_id?: string;
  created_at: string;
}

export function shareKey(id: string): string {
  return `${SHARE_PREFIX}${id}`;
}

export async function setShareOwner(userId: string): Promise<void> {
  await set(SHARE_OWNER_KEY, userId);
}

export async function clearShareOwner(): Promise<void> {
  await del(SHARE_OWNER_KEY);
}

/** Keep one share on this device. Returns its id, which becomes the note's id on this device. */
export async function storeShare(form: FormData): Promise<string> {
  const word = (name: string): string => {
    const v = form.get(name);
    return typeof v === "string" ? v : "";
  };
  const photos: SharedPhoto[] = [];
  let refused = 0;
  for (const file of form.getAll("photos")) {
    if (typeof file === "string") continue;
    if (!PHOTO_TYPES.has(file.type) || file.size === 0 || file.size > MAX_PHOTO_BYTES) {
      refused += 1;
      continue;
    }
    photos.push({ buffer: await file.arrayBuffer(), type: file.type });
  }
  const share: StoredShare = {
    title: word("title"),
    text: word("text"),
    url: word("url"),
    photos,
    refused,
    created_at: new Date().toISOString(),
  };
  const owner: unknown = await get(SHARE_OWNER_KEY);
  if (typeof owner === "string") share.owner_user_id = owner;
  const id = randomUuid();
  await set(shareKey(id), share);
  return id;
}

export async function readShare(id: string): Promise<StoredShare | undefined> {
  return get<StoredShare>(shareKey(id));
}

export async function deleteShare(id: string): Promise<void> {
  await del(shareKey(id));
}

export async function listShareIds(): Promise<string[]> {
  return (await keys())
    .filter((k): k is string => typeof k === "string" && k.startsWith(SHARE_PREFIX))
    .map((k) => k.slice(SHARE_PREFIX.length));
}
