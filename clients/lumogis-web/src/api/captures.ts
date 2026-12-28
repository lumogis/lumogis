// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Phase 5 capture API — QuickCapture UI (`POST /api/v1/captures`, attachments, transcribe).

import { describeError, statusSentence, type DescribedError } from "@/copy/errors";

import { ApiClient, ApiError } from "./client";
import type { components } from "./generated/openapi";

export type CaptureCreateRequest = components["schemas"]["CaptureCreateRequest"];
export type CaptureCreated = components["schemas"]["CaptureCreated"];
export type CaptureDetail = components["schemas"]["CaptureDetail"];
export type CaptureListItem = components["schemas"]["CaptureListItem"];
export type CaptureListResponse = components["schemas"]["CaptureListResponse"];
export type CapturePatchRequest = components["schemas"]["CapturePatchRequest"];
export type CaptureAttachmentSummary = components["schemas"]["CaptureAttachmentSummary"];
export type CaptureTranscriptSummary = components["schemas"]["CaptureTranscriptSummary"];
export type CaptureTranscribeRequest = components["schemas"]["CaptureTranscribeRequest"];
export type OlderNotesOffer = components["schemas"]["OlderNotesOffer"];
export type OlderNotesAnswer = components["schemas"]["OlderNotesAnswer"];
export type NoteLearnResponse = components["schemas"]["NoteLearnResponse"];
export type CaptureLinkSummary = components["schemas"]["CaptureLinkSummary"];
export type CaptureLinksReadResponse = components["schemas"]["CaptureLinksReadResponse"];
/** Computed by the server; clients never work out "changed" themselves. */
export type NoteLearnStatus = NonNullable<CaptureDetail["learn_status"]>;

async function readErrorPayload(res: Response): Promise<string> {
  try {
    const body = (await res.clone().json()) as { detail?: unknown };
    if (typeof body?.detail === "string") return body.detail;
    return JSON.stringify(body?.detail ?? body);
  } catch {
    try {
      return await res.text();
    } catch {
      return res.statusText || "request failed";
    }
  }
}

/**
 * Turn API error payloads into user-facing copy. Supports FastAPI
 * `detail: { error: "…" }`, STT `detail: { code, message }`, and string detail.
 */
export function formatCaptureErrorMessage(status: number, detailPayload: string): string {
  if (status === 401) {
    return statusSentence(401);
  }
  // Anything this mapper has no copy for goes through the shared formatter, so
  // server text and raw codes never reach the page (LUM-1016).
  const fallback = (): string => describeError(new ApiError(status, detailPayload)).message;

  let raw: unknown;
  try {
    raw = JSON.parse(detailPayload);
  } catch {
    return fallback();
  }

  if (raw && typeof raw === "object" && "detail" in raw) {
    const inner = (raw as { detail: unknown }).detail;
    if (typeof inner === "string") {
      raw = inner;
    } else if (inner && typeof inner === "object") {
      raw = inner;
    }
  }

  if (typeof raw === "string") {
    return fallback();
  }

  if (raw && typeof raw === "object") {
    const o = raw as {
      error?: string;
      code?: string;
      message?: string;
    };
    if (typeof o.message === "string" && o.message.length > 0) {
      if (o.code === "stt_disabled" || o.code === "stt_processing_error") {
        return "Transcription is unavailable on the server. Your audio is still saved as an attachment if upload succeeded.";
      }
      if (o.code === "stt_model_missing") {
        return "The speech model is still downloading. Your audio is saved; transcribe it again in a minute.";
      }
      if (o.code === "stt_unreachable") {
        return "The speech engine isn't answering yet. Your audio is saved; transcribe it again in a few minutes.";
      }
      return fallback();
    }
    if (typeof o.code === "string" && o.code.length > 0) {
      return fallback();
    }
    const err = o.error;
    if (typeof err === "string") {
      switch (err) {
        case "capture_not_found":
        case "attachment_not_found":
          return "That capture or attachment was not found.";
        case "attachment_blob_missing":
          return "The file is missing on the server.";
        case "file_too_large":
          return "File is too large for the server limit.";
        case "mime_type_not_allowed":
          return "This file type is not allowed.";
        case "capture_no_pending_audio":
          return "No audio is waiting for transcription, or all clips are already transcribed.";
        case "note_is_checklist":
          return "Lumogis doesn't learn from checklists.";
        case "note_delete_unavailable":
          return "Couldn't delete this note just now. Nothing was removed. Try again in a minute.";
        case "attachment_not_audio":
          return "That attachment is not audio; pick an audio file or recording.";
        case "idempotency_key_conflict":
          return "This note may already be on your server. Check your notes, then discard this copy.";
        default:
          return fallback();
      }
    }
  }

  return fallback();
}

/** Capture-specific copy for an API failure; the raw text goes to `details` (admins only). */
export function describeCaptureError(e: unknown, action: string): DescribedError {
  const described = describeError(e, { action });
  if (e instanceof ApiError) return { ...described, message: formatCaptureErrorMessage(e.status, e.detail) };
  return described;
}

/** An optional `AbortSignal`, for the upload protocol's timeouts and the editor's open timeout. */
export interface CaptureRequestOptions {
  signal?: AbortSignal;
}

export async function createCapture(
  client: ApiClient,
  body: CaptureCreateRequest,
  opts: CaptureRequestOptions = {},
): Promise<CaptureCreated> {
  return client.postJson<CaptureCreateRequest, CaptureCreated>("/api/v1/captures", body, {
    signal: opts.signal,
  });
}

export async function getCapture(
  client: ApiClient,
  captureId: string,
  opts: CaptureRequestOptions = {},
): Promise<CaptureDetail> {
  return client.getJson<CaptureDetail>(`/api/v1/captures/${encodeURIComponent(captureId)}`, {
    signal: opts.signal,
  });
}

export async function uploadCaptureAttachment(
  client: ApiClient,
  captureId: string,
  file: File,
  clientAttachmentId?: string,
  opts: CaptureRequestOptions = {},
): Promise<CaptureAttachmentSummary> {
  const fd = new FormData();
  fd.append("file", file);
  if (clientAttachmentId && clientAttachmentId.length > 0) {
    fd.append("client_attachment_id", clientAttachmentId);
  }
  const res = await client.fetch(`/api/v1/captures/${encodeURIComponent(captureId)}/attachments`, {
    method: "POST",
    body: fd,
    signal: opts.signal,
  });
  if (!res.ok) {
    throw new ApiError(res.status, await readErrorPayload(res));
  }
  return (await res.json()) as CaptureAttachmentSummary;
}

/** Remove one attachment from a note (online only; nothing is queued). */
export async function deleteCaptureAttachment(
  client: ApiClient,
  captureId: string,
  attachmentId: string,
): Promise<void> {
  await client.delete(
    `/api/v1/captures/${encodeURIComponent(captureId)}/attachments/${encodeURIComponent(attachmentId)}`,
  );
}

/**
 * The attachment's bytes. Auth is a bearer token, not a cookie, so a plain `<img src>` would
 * 401: the caller makes (and revokes) an object URL from this Blob. `client.fetch`, because an
 * idempotent GET may refresh the token on a 401 and replay.
 */
export async function fetchCaptureAttachmentBlob(
  client: ApiClient,
  captureId: string,
  attachmentId: string,
): Promise<Blob> {
  const res = await client.fetch(
    `/api/v1/captures/${encodeURIComponent(captureId)}/attachments/${encodeURIComponent(attachmentId)}`,
  );
  if (!res.ok) {
    throw new ApiError(res.status, await readErrorPayload(res));
  }
  return res.blob();
}

/** How many notes saved before notes went into chat by themselves are still waiting. */
export async function getOlderNotes(client: ApiClient): Promise<OlderNotesOffer> {
  return client.getJson<OlderNotesOffer>("/api/v1/captures/older-notes");
}

/** Answer the one-time older-notes offer: use them in chat, or keep them out. */
export async function answerOlderNotes(
  client: ApiClient,
  useInChat: boolean,
): Promise<OlderNotesAnswer> {
  return client.postJson<{ use_in_chat: boolean }, OlderNotesAnswer>(
    "/api/v1/captures/older-notes",
    { use_in_chat: useInChat },
  );
}

export async function transcribeCapture(
  client: ApiClient,
  captureId: string,
  body: CaptureTranscribeRequest = {},
): Promise<CaptureTranscriptSummary> {
  return client.postJson<CaptureTranscribeRequest, CaptureTranscriptSummary>(
    `/api/v1/captures/${encodeURIComponent(captureId)}/transcribe`,
    body,
  );
}

// The notes list (offset paging), edit, delete.

export async function listCaptures(
  client: ApiClient,
  opts: { limit?: number; offset?: number; q?: string } = {},
): Promise<CaptureListResponse> {
  const qs = new URLSearchParams();
  if (opts.limit != null) qs.set("limit", String(opts.limit));
  if (opts.offset != null) qs.set("offset", String(opts.offset));
  if (opts.q) qs.set("q", opts.q);
  const suffix = qs.toString();
  return client.getJson<CaptureListResponse>(
    `/api/v1/captures${suffix ? `?${suffix}` : ""}`,
  );
}

export async function patchCapture(
  client: ApiClient,
  captureId: string,
  body: CapturePatchRequest,
  opts: CaptureRequestOptions = {},
): Promise<CaptureDetail> {
  return client.patchJson<CapturePatchRequest, CaptureDetail>(
    `/api/v1/captures/${encodeURIComponent(captureId)}`,
    body,
    { signal: opts.signal },
  );
}

/** "Learn from this note": queued in the background; `learn_status` on the note says how it went. */
export async function learnCapture(client: ApiClient, captureId: string): Promise<NoteLearnResponse> {
  return client.postJson<Record<string, never>, NoteLearnResponse>(
    `/api/v1/captures/${encodeURIComponent(captureId)}/learn`,
    {},
  );
}

/**
 * "Read the page" for one link of a note: queued in the background. The server decides whether
 * the link may be tried again (`can_retry`); the note's `links` tell how it went.
 */
export async function readNoteLink(
  client: ApiClient,
  captureId: string,
  linkId: string,
): Promise<CaptureLinksReadResponse> {
  return client.postJson<Record<string, never>, CaptureLinksReadResponse>(
    `/api/v1/captures/${encodeURIComponent(captureId)}/links/${encodeURIComponent(linkId)}/read`,
    {},
  );
}

export async function deleteCapture(client: ApiClient, captureId: string): Promise<void> {
  await client.delete(`/api/v1/captures/${encodeURIComponent(captureId)}`);
}
