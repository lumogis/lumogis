// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Every user-facing string of "attach a file or photo in a chat" (LUM-1017), in one place.
// Lumogis Web is English-only today; keeping the strings together means a later
// translation covers them, including the question sent for a message that is only files.

import type { ChatAttachment, ChatAttachmentTurnInfo, MessageAttachment } from "../../../api/chatAttachments";

export const ATTACH_BUTTON_LABEL = "Attach a file or photo";
// LUM-1048: the Add sheet ("+") and its rows.
export const ADD_SHEET_TITLE = "Add";
export const ADD_CAMERA = "Camera";
export const ADD_PHOTOS = "Photos";
export const ADD_FILES = "Files";
export const ATTACHED_FILES_LABEL = "Attached files";
export const DROP_TO_ATTACH = "Drop to attach";

/** The question sent when a message is only files (the text is saved as the question). */
export const EMPTY_QUESTION_ONE_FILE = "What is in this file?";
export const EMPTY_QUESTION_MANY_FILES = "What is in these files?";
export function emptyQuestion(fileCount: number): string {
  return fileCount === 1 ? EMPTY_QUESTION_ONE_FILE : EMPTY_QUESTION_MANY_FILES;
}

// --- a chip in the composer ---------------------------------------------------------
export const READING = "Reading…";
export const READY = "Ready";
export const READY_NO_TEXT = "Ready — no text found";
export const UPLOADING_PREFIX = "Uploading…";
export const RETRY_LABEL = "Retry";

export function uploadingLabel(pct: number): string {
  return `${UPLOADING_PREFIX} ${Math.max(0, Math.min(100, Math.round(pct)))}%`;
}

/** A scanned document read only in part: "Read the first 20 pages". */
export function pagesReadLabel(limit: number | null): string {
  return limit !== null && limit > 0 ? `Read the first ${limit} pages` : "Only the first pages were read";
}

export function removeLabel(name: string): string {
  return `Remove ${name}`;
}
export function retryLabel(name: string): string {
  return `Retry ${name}`;
}

/** Why a read failed, from the attachment's `error` code. */
export function readFailedLabel(error: ChatAttachment["error"]): string {
  if (error === "interrupted") return "Reading was interrupted";
  if (error === "storage_missing") return "This file is no longer available";
  return "Couldn't read this file";
}

// --- sending ---------------------------------------------------------------------------
export function waitingLabel(names: readonly string[]): string {
  return names.length === 1 ? `Waiting for ${names[0]} to be read…` : `Waiting for ${names.length} files to be read…`;
}
export const WAITING_SLOW = "This is taking longer than usual.";
export const CANCEL_LABEL = "Cancel";
export function removeOrRetryLabel(name: string): string {
  return `Remove or retry ${name} before sending.`;
}
export const ATTACHMENT_ALREADY_SENT = "That file is already on an earlier message. Attach it again.";
/** A send whose files turned out to be on an earlier message: they leave the composer (LUM-1191). */
export function alreadySentRemoved(count: number): string {
  return count === 1
    ? "The file was already sent with an earlier message, so it was removed here."
    : "The files were already sent with an earlier message, so they were removed here.";
}
export const ATTACHMENT_IN_OTHER_CHAT = "That file belongs to another chat. Attach it again.";

/** Core's refusals of the attachment ids on a turn, as the page shows them; null = not one of them. */
export function attachmentSendError(status: number, code: string): string | null {
  if (status === 409 && code === "attachment_already_sent") return ATTACHMENT_ALREADY_SENT;
  if (status === 409 && code === "attachment_in_other_chat") return ATTACHMENT_IN_OTHER_CHAT;
  return null;
}

/** Under the composer's chips when a photo is attached and the model cannot see photos. */
export const BLIND_MODEL_HINT = "This model reads the text in photos.";

// --- the note under an answer ----------------------------------------------------------
const BLIND_WITH_TEXT = "This model can't see images, so Lumogis read the text in the photo.";
const BLIND_NO_TEXT =
  "This model can't see images, and Lumogis found no text in the photo. An admin can add a model that can see photos.";

const SEEN_LIMIT = "Only some of the photos were shown to the model, so Lumogis used the text it read from the rest.";

/** The notes to show under an answer, from what Core says the model got of each file. */
export function answerNotes(
  info: readonly ChatAttachmentTurnInfo[],
  attachments: readonly MessageAttachment[],
  modelAcceptsImages?: boolean,
): string[] {
  const byId = new Map(attachments.map((a) => [a.attachment_id, a]));
  const notes: string[] = [];
  const add = (note: string): void => {
    if (!notes.includes(note)) notes.push(note);
  };
  for (const item of info) {
    const file = byId.get(item.attachment_id);
    // A Library photo is never sent as an image (Core reads its text only), so the photo notes do not apply.
    if (file?.kind === "image" && file.source !== "library" && !item.image_sent) {
      // A model that can see photos still gets only a few per request (a count and a budget cap).
      if (modelAcceptsImages === true) add(SEEN_LIMIT);
      else add(item.text === "none" ? BLIND_NO_TEXT : BLIND_WITH_TEXT);
    }
    if (item.text === "partial") add(`${file?.filename ?? "A file"} is long, so Lumogis used the parts that fit.`);
    // A Library document is read again each turn. "none" means it was gone, or there was no room
    // left for it after the other files; either way the answer was made without it.
    if (file?.source === "library" && item.text === "none") {
      add(`${file.filename} was not available to Lumogis for this answer, so it answered without it.`);
    }
  }
  return notes;
}

// --- a chip on a sent message ------------------------------------------------------------

/** What a sent attachment's Library state says; `kept` has no label (the chip is a link). */
export function libraryLabel(state: MessageAttachment["library"], source: MessageAttachment["source"] = "upload"): string | null {
  if (source === "library") {
    // A document attached from the Library is never "filing" or "not filed"; it is there or it is not.
    return state === "removed" ? "No longer available" : null;
  }
  switch (state) {
    case "kept":
      return null;
    case "filing":
      return "Adding to Library…";
    case "removed":
      return "Removed from Library";
    case "failed":
      return "Not added to Library. Upload it there to keep it.";
    case "not_filed":
    default:
      return "Not added to Library";
  }
}
