// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Admin → Health and backups → Data check (LUM-970): /api/v1/admin/integrity. The routes answer
// `{"error": "<code>"}`, which ApiError keeps as its JSON `detail`; `integrityErrorCode`
// reads it back.

import { downloadBlob } from "../lib/downloadBlob";
import { ApiError, type ApiClient } from "./client";

export type FindingKind =
  | "file_untracked"
  | "file_missing"
  | "document_no_vectors"
  | "vectors_orphaned"
  | "checksum_mismatch";

export const FINDING_KINDS: ReadonlyArray<FindingKind> = [
  "file_untracked",
  "file_missing",
  "document_no_vectors",
  "vectors_orphaned",
  "checksum_mismatch",
];

export type OfferedAction = "reingest" | "remove" | "download";

export interface IntegrityRunStats {
  skipped_legacy: number;
  checksum_checked: number;
  deleted_document_files: number;
  vectors_skipped: number;
  duration_ms: number;
}

export interface IntegrityRun {
  id: number;
  mode: "full" | "recheck";
  trigger: "schedule" | "admin";
  started_at: string;
  finished_at: string | null;
  status: "running" | "done" | "failed" | "interrupted";
  counts: { kinds: Partial<Record<FindingKind, number>>; stats: Partial<IntegrityRunStats> };
  error: string | null;
}

export interface IntegritySummary {
  enabled: boolean;
  schedule: string;
  running: boolean;
  last_run: IntegrityRun | null;
  open_counts: Record<FindingKind, number>;
  checksum_last_full_pass_at: string | null;
}

export interface IntegrityFinding {
  id: number;
  kind: FindingKind;
  area: string;
  path: string | null;
  user_id: string | null;
  detail: Record<string, unknown>;
  first_seen_at: string;
  last_seen_at: string;
  resolved_at: string | null;
  informational: boolean;
  actions: OfferedAction[];
  actions_note?: string | null;
}

export interface IntegrityFindingList {
  findings: IntegrityFinding[];
  next_cursor: number | null;
}

const BASE = "/api/v1/admin/integrity";

export function getIntegritySummary(client: ApiClient): Promise<IntegritySummary> {
  return client.getJson<IntegritySummary>(BASE);
}

export function listIntegrityFindings(
  client: ApiClient,
  opts: { kind?: FindingKind | null; cursor?: number | null; limit?: number } = {},
): Promise<IntegrityFindingList> {
  const q = new URLSearchParams({ limit: String(opts.limit ?? 50) });
  if (opts.kind) q.set("kind", opts.kind);
  if (opts.cursor != null) q.set("cursor", String(opts.cursor));
  return client.getJson<IntegrityFindingList>(`${BASE}/findings?${q.toString()}`);
}

export function startIntegrityRun(
  client: ApiClient,
  body: { mode: "full" } | { mode: "recheck"; finding_ids: number[] },
): Promise<{ run_id: number }> {
  return client.postJson<typeof body, { run_id: number }>(`${BASE}/runs`, body);
}

export function applyIntegrityAction(
  client: ApiClient,
  findingId: number,
  action: "reingest" | "remove",
): Promise<{ finding: IntegrityFinding; result: string }> {
  return client.postJson<{ confirm: true }, { finding: IntegrityFinding; result: string }>(
    `${BASE}/findings/${findingId}/actions/${action}`,
    { confirm: true },
  );
}

export function integrityDownloadPath(findingId: number): string {
  return `${BASE}/findings/${findingId}/download`;
}

/** Download a finding's file as a blob (the bearer token is not sent by a plain link). */
export async function downloadIntegrityFile(
  client: ApiClient,
  findingId: number,
  filename: string,
): Promise<void> {
  const res = await client.fetchOnce(integrityDownloadPath(findingId));
  if (!res.ok) throw new ApiError(res.status, await res.text());
  downloadBlob(await res.blob(), filename);
}

export function integrityExportPath(
  opts: { kind?: FindingKind | null; status?: "open" | "resolved" } = {},
): string {
  const q = new URLSearchParams({ status: opts.status ?? "open" });
  if (opts.kind) q.set("kind", opts.kind);
  return `${BASE}/findings.csv?${q.toString()}`;
}

const pad2 = (n: number): string => String(n).padStart(2, "0");

/** The household's local day. The server's own file name uses the UTC day (for `curl`). */
function localDate(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

/** Download the findings (the page's filter) as a CSV file. Same-origin, so the two
 *  `X-Lumogis-Export-*` headers are readable. */
export async function downloadIntegrityExport(
  client: ApiClient,
  opts: { kind?: FindingKind | null; status?: "open" | "resolved" } = {},
  today: Date = new Date(),
): Promise<{ rows: number; truncatedAt: number | null }> {
  const res = await client.fetchOnce(integrityExportPath(opts));
  if (!res.ok) throw new ApiError(res.status, await res.text());
  const rows = Number(res.headers.get("X-Lumogis-Export-Rows") ?? 0);
  const cut = res.headers.get("X-Lumogis-Export-Truncated");
  const truncatedAt = cut === null ? null : Number(cut);
  const stem = `lumogis-data-check-${localDate(today)}`;
  downloadBlob(await res.blob(), truncatedAt === null ? `${stem}.csv` : `${stem}-newest-${truncatedAt}.csv`);
  return { rows, truncatedAt };
}

/** The route's `{"error": code}`, or null. */
export function integrityErrorCode(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null;
  try {
    const body = JSON.parse(err.detail) as { error?: unknown };
    return typeof body.error === "string" ? body.error : null;
  } catch {
    return null;
  }
}

/** Plain words for an error from these routes. */
export function integrityErrorText(err: unknown): string {
  switch (integrityErrorCode(err)) {
    case "integrity_check_running":
      return "A check is already running.";
    case "integrity_unavailable":
      return "The data check is unavailable right now.";
    case "audit_unavailable":
      return "Lumogis could not record this action, so it did not do it.";
    case "finding_resolved":
      return "That is already fixed. Re-check to refresh the list.";
    case "action_not_applicable":
      return "That action no longer applies to this item.";
    case "source_unavailable":
      return "The file is gone from disk, so it cannot be indexed again.";
    case "file_not_found":
      return "The file is no longer on disk.";
    case "path_outside_data_folders":
      return "Lumogis will not touch a file outside its own folders.";
    case "data_folder_problem":
      return "A data folder is missing or not mounted. Mount it and check again.";
    case "purge_partial":
      return "Removed from the document index, but not everywhere. Check again later.";
    case "purge_failed":
      return "The document was not removed. Try again.";
    case "move_failed":
      return "Lumogis could not move the file. Nothing was changed.";
    default:
      return err instanceof ApiError && err.status === 403
        ? "Admin role required."
        : "Something went wrong. Nothing was changed.";
  }
}
