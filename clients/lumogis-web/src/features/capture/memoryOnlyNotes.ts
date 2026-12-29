// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Which open notes hold a photo or recording that exists only on the page, because the device
// could not store it (LUM-1191). Sign-out and the shell's navigation ask before they close such a
// note. Only the note's local id is kept: no words, names or files. An editor takes its id out
// when it unmounts.

import type { ConfirmOptions } from "../../components/page/ConfirmDialog";

/** The question before such a note is left. */
export const LEAVE_UNSAVED: ConfirmOptions = {
  title: "Leave without saving?",
  description:
    "A photo or recording couldn't be kept on this device. If you leave now, it is lost. You can download it first.",
  confirmLabel: "Leave",
  cancelLabel: "Stay",
};

/** A device store that does not answer must not hold the member. */
const STORING_WAIT_MS = 5000;

const open = new Set<string>();
// Photos and recordings on their way into storage: each may yet exist only on the page.
const storing = new Set<Promise<void>>();

export function trackStoring(work: Promise<void>): void {
  storing.add(work);
  void work.finally(() => storing.delete(work));
}

export function setMemoryOnly(localId: string, on: boolean): void {
  if (on) open.add(localId);
  else open.delete(localId);
}

export function hasMemoryOnly(): boolean {
  return open.size > 0;
}

export function isStoring(): boolean {
  return storing.size > 0;
}

/** True when leaving now could lose a photo or recording. */
export function mayLoseMedia(): boolean {
  return hasMemoryOnly() || isStoring();
}

/** Wait for what is on its way into storage, at most five seconds. */
export async function settleStoring(): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const slow = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, STORING_WAIT_MS);
  });
  const stored = async (): Promise<void> => {
    while (storing.size > 0) await Promise.all(storing);
  };
  await Promise.race([stored(), slow]);
  clearTimeout(timer);
}
