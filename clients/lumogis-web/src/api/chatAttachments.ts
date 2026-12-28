// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Files and photos attached inside a chat (LUM-1017). Hand-written wire types, pinned
// against `orchestrator/models/api_v1.py` (`ChatAttachmentResponse`, `MessageAttachmentDTO`,
// `ChatAttachmentTurnInfo`, `IngestLimitsResponse`) and `routes/api_v1/chat_attachments.py`.
//
// An attachment is uploaded first (`POST /chat/attachments`, 202, status `reading`), polled
// until `ready`, and only then named in `attachment_ids` of the chat turn. Core files it in
// the member's Library when the message is sent, never before.
//
// A second kind (`source: "library"`, LUM-1030) is a document already in the Library, attached
// by its id (`POST /chat/attachments/library`, 201, ready at once). It holds no file and no
// text: Core reads the document again on every turn, within what the reader can still see.

import { ApiError, apiErrorFrom, type ApiClient } from "./client";
import { formatBytes } from "./emailAttachments";

export type ChatAttachmentKind = "image" | "document";
export type ChatAttachmentStatus = "reading" | "ready" | "failed";
export type ChatAttachmentErrorCode = "extract_failed" | "interrupted" | "storage_missing";
/** Where an attachment came from. Absent means an upload (Core's default). */
export type ChatAttachmentSource = "upload" | "library";

/** `ChatAttachmentResponse`: the upload, the poll and the retry all answer with it. */
export interface ChatAttachment {
  attachment_id: string;
  filename: string;
  kind: ChatAttachmentKind;
  mime_type: string;
  size_bytes: number;
  status: ChatAttachmentStatus;
  error: ChatAttachmentErrorCode | null;
  /** Ready, and the read found text. */
  has_text: boolean;
  text_truncated: boolean;
  /** More than 0 means only the first pages of a scan were read. */
  ocr_pages_skipped: number;
  /** The page cap used, for the chip copy ("Read the first 20 pages"). */
  pages_read_limit: number | null;
  source?: ChatAttachmentSource;
}

/** Where a sent attachment stands in the member's Library, resolved per reader (never a grant). */
export type AttachmentLibraryState = "filing" | "kept" | "removed" | "not_filed" | "failed";

/** `MessageAttachmentDTO`: an attachment on a saved user message. */
export interface MessageAttachment {
  attachment_id: string;
  filename: string;
  kind: ChatAttachmentKind;
  /** The Library document the reader may open; null when there is none or it is not theirs. */
  document_id: number | null;
  library: AttachmentLibraryState;
  source?: ChatAttachmentSource;
}

/** `ChatAttachmentTurnInfo`: what the model got of one attachment, on the first stream chunk. */
export interface ChatAttachmentTurnInfo {
  attachment_id: string;
  /** This model saw the photo itself. */
  image_sent: boolean;
  /** How much of the file's text reached the model. */
  text: "whole" | "partial" | "none";
}

/** `GET /api/v1/ingest/limits`: what both file pickers read, so the browser and Core agree. */
export interface IngestLimits {
  max_file_bytes: number;
  max_image_bytes: number;
  max_image_pixels: number;
  document_extensions: string[];
  image_extensions: string[];
  image_mime_types: string[];
  /** Photo reading is on; with it off, photos still work in chat but are not filed. */
  ocr_enabled: boolean;
  max_attachments_per_message: number;
  chat_ocr_max_pages: number;
}

const BASE = "/api/v1/chat/attachments";

export async function uploadChatAttachment(
  client: ApiClient,
  file: File,
  opts: { onProgress?: (loaded: number, total: number) => void; signal?: AbortSignal } = {},
): Promise<ChatAttachment> {
  const form = new FormData();
  form.append("file", file);
  const res = await client.uploadWithProgress(BASE, form, opts);
  if (!res.ok) throw await apiErrorFrom(res);
  return (await res.json()) as ChatAttachment;
}

export function getChatAttachment(client: ApiClient, id: string, signal?: AbortSignal): Promise<ChatAttachment> {
  return client.getJson<ChatAttachment>(`${BASE}/${encodeURIComponent(id)}`, { signal });
}

/** Remove an attachment that was never sent. Core answers 409 once it is on a message. */
export function deleteChatAttachment(client: ApiClient, id: string): Promise<void> {
  return client.delete(`${BASE}/${encodeURIComponent(id)}`);
}

export function retryChatAttachment(client: ApiClient, id: string): Promise<ChatAttachment> {
  return client.postJson<Record<string, never>, ChatAttachment>(`${BASE}/${encodeURIComponent(id)}/retry`, {});
}

/** Attach a document that is already in the Library; Core reads it live on every turn. */
export function attachLibraryDocument(client: ApiClient, documentId: number): Promise<ChatAttachment> {
  return client.postJson<{ document_id: number }, ChatAttachment>(`${BASE}/library`, { document_id: documentId });
}

export function getIngestLimits(client: ApiClient, signal?: AbortSignal): Promise<IngestLimits> {
  return client.getJson<IngestLimits>("/api/v1/ingest/limits", { signal });
}

/**
 * The route's machine-readable code from an error: the `code` field, or the body's
 * `detail` as a string, or `detail.error` / `detail.code` (Core's chat routes use
 * `{"detail": {"error": "…"}}`). `ApiError.detail` is the response body as JSON text.
 */
export function attachmentErrorCode(err: ApiError): string | null {
  if (err.code) return err.code;
  try {
    const body = JSON.parse(err.detail) as { detail?: unknown };
    const inner = body?.detail;
    if (typeof inner === "string") return inner;
    if (inner !== null && typeof inner === "object") {
      const o = inner as { error?: unknown; code?: unknown };
      if (typeof o.error === "string") return o.error;
      if (typeof o.code === "string") return o.code;
    }
  } catch {
    /* a plain-text detail */
  }
  return err.detail.length > 0 ? err.detail : null;
}

const GENERIC = "Couldn't attach that file.";

/** The sentence a member reads when an upload is refused. `limits` fills in the sizes. */
export function messageForAttachmentError(err: unknown, limits?: IngestLimits | null): string {
  if (!(err instanceof ApiError)) return GENERIC;
  const code = attachmentErrorCode(err);
  if (err.status === 0) return "Couldn't reach Lumogis. Check the connection and try again.";
  if (err.status === 413) {
    if (code === "image_too_large") return "That photo is too large to read.";
    return limits
      ? `That file is too large to attach (limit ${formatBytes(limits.max_image_bytes)} for photos, ${formatBytes(limits.max_file_bytes)} for documents).`
      : "That file is too large to attach.";
  }
  if (err.status === 415) {
    if (code === "unsupported_image") {
      return "Lumogis can read JPEG, PNG and WebP photos. Take a screenshot or save it as JPEG and try again.";
    }
    return "Lumogis can't read this type of file.";
  }
  if (err.status === 404 && code === "document_not_found") return "That document is no longer in your Library.";
  if (err.status === 409 && code === "document_not_indexed") {
    return "That document is still being read. Try again when it is ready.";
  }
  if (err.status === 422 && code === "duplicate_document") return "That document is already attached.";
  if (err.status === 429) return "Too many files are waiting to be sent. Send or remove some first.";
  if (err.status === 507) return "Couldn't save the file. There is no space left on the Lumogis computer.";
  if (err.status === 422 && code === "file_required") return "That file is empty.";
  return GENERIC;
}
