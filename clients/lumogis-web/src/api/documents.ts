// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Document library API client (LUM-160).

import { downloadBlob } from "../lib/downloadBlob";
import { parseFilenameFromContentDisposition } from "../util/contentDisposition";
import { apiErrorFrom, type ApiClient } from "./client";
import type { TextSpan } from "./conversations";

export type DocumentStatus = "indexing" | "indexed" | "failed";

// LUM-157 — household document sharing lifecycle. ``partial`` is a
// terminal-but-incomplete share (some sections still indexing).
export type ShareStatus =
  | "personal"
  | "sharing"
  | "shared"
  | "unsharing"
  | "partial";

export interface DocumentSummary {
  document_id: number | null;
  in_flight_job_id?: number | null;
  display_name: string;
  file_path: string;
  file_type: string;
  chunk_count: number;
  entity_count: number;
  scope: string;
  status: DocumentStatus;
  indexed_at: string | null;
  error_message: string | null;
  // LUM-157 — additive + defaulted server-side, so older payloads still parse.
  share_status?: ShareStatus;
  in_flight_share_job_id?: number | null;
  is_owner?: boolean;
  /** The family folder shares it; it leaves Family only with its file (LUM-893). */
  in_family_folder?: boolean;
  // LUM-585 — "Shared by {member}" attribution (non-owner detail view only).
  shared_by?: string | null;
}

export interface DocumentEntityLink {
  entity_id: string;
  name: string;
  entity_type: string;
}

export interface DocumentDetail extends DocumentSummary {
  file_hash: string | null;
  entities: DocumentEntityLink[];
  source_available: boolean;
}

export interface DocumentListResponse {
  documents: DocumentSummary[];
  /** More rows after this page. Optional: an older server does not send it. */
  has_more?: boolean;
}

export interface DocumentProjectRef {
  project_id: string;
  name: string;
}

/** One document found by name, content or both (`GET /api/v1/documents/search`). */
export interface DocumentSearchHit {
  document_id: number;
  display_name: string;
  file_path: string;
  file_type: string;
  scope: "personal" | "shared" | "system";
  is_owner: boolean;
  indexed_at: string | null;
  matched_in: ("name" | "content")[];
  /** Code-point offsets into `display_name`. */
  name_highlights: TextSpan[];
  excerpt: string;
  /** Code-point offsets into `excerpt`. */
  highlights: TextSpan[];
  projects: DocumentProjectRef[];
}

export interface DocumentSearchResponse {
  hits: DocumentSearchHit[];
  /** True when only file names were searched. */
  degraded: boolean;
  reason: "embedder_not_ready" | "vector_store_unavailable" | null;
}

export interface DocumentDeleteResponse {
  document_id: number;
  deleted: boolean;
  partial: boolean;
  errors: string[];
}

export interface ReingestQueuedResponse {
  document_id: number;
  job_id: number;
  queued: boolean;
}

export interface ShareQueuedResponse {
  document_id: number;
  job_id: number;
  share_status: "sharing" | "unsharing";
}

/** True when the share lifecycle is in a state the badge should treat as shared. */
export function isShared(status: ShareStatus | undefined): boolean {
  return status === "shared" || status === "partial";
}

export interface ListDocumentsOptions {
  /** LUM-1040: keep documents whose name contains this (the Library picker's search). */
  q?: string;
  limit?: number;
  offset?: number;
  /** Only documents shared with the household. */
  shared?: boolean;
}

export async function listDocuments(
  client: ApiClient,
  signal?: AbortSignal,
  options: ListDocumentsOptions = {},
): Promise<DocumentListResponse> {
  const query = new URLSearchParams();
  if (options.limit !== undefined) query.set("limit", String(options.limit));
  const q = options.q?.trim();
  if (q) query.set("q", q);
  if (options.offset) query.set("offset", String(options.offset));
  if (options.shared) query.set("shared", "true");
  const qs = query.toString();
  return client.getJson<DocumentListResponse>(`/api/v1/documents${qs ? `?${qs}` : ""}`, {
    signal,
  });
}

export async function searchDocuments(
  client: ApiClient,
  params: { q: string; limit: number; projectId?: string },
  signal?: AbortSignal,
): Promise<DocumentSearchResponse> {
  const query = new URLSearchParams({ q: params.q, limit: String(params.limit) });
  if (params.projectId) query.set("project_id", params.projectId);
  return client.getJson<DocumentSearchResponse>(`/api/v1/documents/search?${query.toString()}`, {
    signal,
  });
}

export async function getDocument(
  client: ApiClient,
  documentId: number,
  signal?: AbortSignal,
): Promise<DocumentDetail> {
  return client.getJson<DocumentDetail>(
    `/api/v1/documents/${encodeURIComponent(String(documentId))}`,
    { signal },
  );
}

/** Save the file a document was read from. `fallbackName` is used when the answer names none. */
export async function downloadOriginal(
  client: ApiClient,
  documentId: number,
  fallbackName: string,
): Promise<void> {
  const res = await client.fetch(
    `/api/v1/documents/${encodeURIComponent(String(documentId))}/download`,
  );
  if (!res.ok) throw await apiErrorFrom(res);
  const name = parseFilenameFromContentDisposition(res.headers.get("Content-Disposition"));
  downloadBlob(await res.blob(), name ?? fallbackName);
}

export async function deleteDocument(
  client: ApiClient,
  documentId: number,
): Promise<DocumentDeleteResponse> {
  return client.delete<DocumentDeleteResponse>(
    `/api/v1/documents/${encodeURIComponent(String(documentId))}`,
  );
}

export async function reingestDocument(
  client: ApiClient,
  documentId: number,
  body?: { force?: boolean },
): Promise<ReingestQueuedResponse> {
  return client.postJson<{ force?: boolean }, ReingestQueuedResponse>(
    `/api/v1/documents/${encodeURIComponent(String(documentId))}/reingest`,
    body ?? {},
  );
}

/** Share a personal document with the household (LUM-157) → 202 + job_id. */
export async function publishDocument(
  client: ApiClient,
  documentId: number,
): Promise<ShareQueuedResponse> {
  return client.postJson<Record<string, never>, ShareQueuedResponse>(
    `/api/v1/documents/${encodeURIComponent(String(documentId))}/publish`,
    {},
  );
}

/** Stop sharing a document with the household (LUM-157) → 202 + job_id. */
export async function unpublishDocument(
  client: ApiClient,
  documentId: number,
): Promise<ShareQueuedResponse> {
  return client.delete<ShareQueuedResponse>(
    `/api/v1/documents/${encodeURIComponent(String(documentId))}/publish`,
  );
}
