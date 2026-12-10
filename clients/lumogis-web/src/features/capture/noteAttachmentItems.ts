// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The list of a note's photos and recordings (LUM-977 step 2b): the row's attachments plus the
// detail's the row does not name.

import type { CaptureAttachmentSummary } from "../../api/captures";
import type { DeviceAttachment } from "../../pwa/captureOutbox";

/** A photo or recording the device store refused: held in memory only, until Download or Discard. */
export interface MemoryItem {
  id: string;
  blob: Blob;
  kind: "image" | "audio";
  mimeType: string;
  reason: string;
}

export interface AttachmentItem {
  key: string;
  kind: "image" | "audio";
  state: "pending" | "uploaded" | "rejected";
  /** The row's attachment (absent for one only the server holds). */
  local?: DeviceAttachment;
  serverAttachmentId?: string;
  error?: string;
}

/** The row's items first, then the detail's the row does not name. */
export function mergeAttachmentItems(
  rowItems: DeviceAttachment[],
  detail: CaptureAttachmentSummary[] | undefined,
): AttachmentItem[] {
  const named = new Set(rowItems.map((a) => a.server_attachment_id).filter((x): x is string => !!x));
  const serverOnly: AttachmentItem[] = (detail ?? [])
    .filter((a) => !named.has(a.id))
    .map((a) => ({ key: `srv:${a.id}`, kind: a.attachment_type, state: "uploaded", serverAttachmentId: a.id }));
  const local: AttachmentItem[] = rowItems.map((a) => ({
    key: `loc:${a.local_attachment_id}`,
    kind: a.kind,
    state: a.state,
    local: a,
    serverAttachmentId: a.server_attachment_id,
    error: a.error,
  }));
  return [...serverOnly, ...local];
}
