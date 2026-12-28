// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Read-only GET /api/v1/admin/diagnostics/update-status.
//
// LUM-1080: `useAdminUpdateStatus()` is the single client entry point for update
// status, shared by the shell's version corner, the phone tab dot and the Health
// card (one request per admin browser per hour). `hasUpdate()` is the single rule
// for "show the red mark"; the Health card keeps its own dismissal-aware rule.

import { useQuery } from "@tanstack/react-query";

import { useAuth, useUser } from "../auth/AuthProvider";
import type { ApiClient } from "./client";

export interface UpdateStatusResponse {
  current_version: string;
  latest_version: string | null;
  update_available: boolean;
  checked: boolean;
  checked_at: string | null;
  release_url: string | null;
  error: string | null;
}

export const ADMIN_UPDATE_STATUS_QUERY_KEY = ["admin", "update-status"] as const;

export function fetchAdminUpdateStatus(client: ApiClient): Promise<UpdateStatusResponse> {
  return client.getJson<UpdateStatusResponse>("/api/v1/admin/diagnostics/update-status");
}

/** A version for display: trimmed, one leading `v`/`V` removed (release tags carry it). */
export function displayVersion(v: string): string {
  return v.trim().replace(/^[vV]/, "");
}

/** True only when the server checked and found a newer release. */
export function hasUpdate(status: UpdateStatusResponse | undefined): boolean {
  return Boolean(status?.checked && status.update_available);
}

/** The release URL when it is a well-formed https URL; null otherwise (it becomes an href). */
export function safeReleaseUrl(url: string | null): string | null {
  if (!url) return null;
  try {
    return new URL(url).protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

export interface AdminUpdateStatus {
  /** Undefined for a non-admin, while loading, and after a failed request. */
  data: UpdateStatusResponse | undefined;
  /** True only for an admin whose request failed. */
  isError: boolean;
}

export function useAdminUpdateStatus(): AdminUpdateStatus {
  const { client } = useAuth();
  const isAdmin = useUser()?.role === "admin";
  const q = useQuery({
    queryKey: ADMIN_UPDATE_STATUS_QUERY_KEY,
    queryFn: () => fetchAdminUpdateStatus(client),
    enabled: isAdmin,
    staleTime: 60 * 60 * 1000,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    // One request on failure is part of the contract (also the app default).
    retry: false,
  });
  // A disabled query still returns its cached data: a demoted admin must not keep it.
  return { data: isAdmin ? q.data : undefined, isError: isAdmin && q.isError };
}
