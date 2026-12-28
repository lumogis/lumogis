// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Client for the in-app update routes under /api/v1/admin/update (LUM-1088).
// The server decides whether an update can run and why not (`refusal`); the Web
// only shows that answer and polls the run. Shapes follow the OpenAPI snapshot.

import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";

import { useAuth, useUser } from "../auth/AuthProvider";
import { ApiError, type ApiClient } from "./client";

export type AppUpdateRefusalCode =
  | "checkout"
  | "install_unknown"
  | "auth_off"
  | "version_pinned"
  | "image_pinned"
  | "backups_off"
  | "no_stack_control"
  | "no_manifest"
  | "manifest_unavailable"
  | "manifest_invalid"
  | "manual_steps"
  | "too_old"
  | "compose_changed"
  | "graph_busy"
  | "part_busy"
  | "in_progress"
  | "previous_run_unresolved";

export type AppUpdateRunCode =
  | "preflight_failed"
  | "compose_invalid"
  | "capture_failed"
  | "pull_failed"
  | "version_mismatch"
  | "compose_mismatch"
  | "backup_failed"
  | "backup_skipped"
  | "backup_partial"
  | "up_failed"
  | "health_failed"
  | "migrations_failed"
  | "safety_backup_failed"
  | "restore_failed"
  | "tags_not_restored"
  | "rollback_up_failed"
  | "rollback_health_failed"
  | "stopped"
  | "interrupted"
  | "launch_failed"
  | "no_stack_control";

export type AppUpdateErrorCode = AppUpdateRefusalCode | "target_changed" | "launch_failed";

export type AppUpdatePhase =
  | "starting"
  | "preflight"
  | "downloading"
  | "backing_up"
  | "restarting"
  | "checking"
  | "rolling_back"
  | "done";

export type AppUpdateResult = "succeeded" | "failed" | "rolled_back" | "rollback_failed";

export interface AppUpdateManualStep {
  id: string;
  introduced_in: string;
  text: string;
  doc_url: string;
}

export interface AppUpdateRefusal {
  code: AppUpdateRefusalCode;
  min_version?: string | null;
  manual_steps?: AppUpdateManualStep[];
}

export interface AppUpdateRun {
  run_id: string;
  phase: AppUpdatePhase;
  result?: AppUpdateResult | null;
  code?: AppUpdateRunCode | null;
  from_version?: string | null;
  target_version: string;
  snapshot_id?: string | null;
  safety_snapshot_id?: string | null;
  restored?: boolean;
  started_at: string;
  updated_at?: string | null;
  finished_at?: string | null;
  health_timeout_sec?: number | null;
  log_file?: string | null;
  /** Core-derived result: a late status file replaces it, so the panel keeps polling. */
  derived?: boolean;
}

export interface AdminAppUpdateState {
  current_version: string;
  latest_version?: string | null;
  release_url?: string | null;
  notes_markdown?: string | null;
  notes_truncated?: boolean;
  can_update?: boolean;
  refusal?: AppUpdateRefusal | null;
  run?: AppUpdateRun | null;
}

export interface AppUpdateRunResponse {
  run?: AppUpdateRun | null;
}

export interface AppUpdateStartResponse {
  run_id: string;
}

/** Body of every 409 / 502 / 503 from the POST. */
export interface AppUpdateErrorBody {
  code: AppUpdateErrorCode;
  latest_version?: string | null;
  detail_code?: string | null;
}

export const APP_UPDATE_STATE_QUERY_KEY = ["admin", "app-update"] as const;
export const APP_UPDATE_RUN_QUERY_KEY = ["admin", "app-update", "run"] as const;

/** Poll cadence while a run is active; slower once Core has been away for a minute. */
export const APP_UPDATE_POLL_MS = 3000;
export const APP_UPDATE_SLOW_POLL_MS = 10_000;
/** Consecutive network errors for this long switch the poll to the slow cadence. */
export const APP_UPDATE_SLOW_AFTER_MS = 60_000;
/** After this long without an answer the page says it lost touch. */
export const APP_UPDATE_LOST_AFTER_MS = 45 * 60_000;

const BASE = "/api/v1/admin/update";

export function fetchAppUpdateState(client: ApiClient): Promise<AdminAppUpdateState> {
  return client.getJson<AdminAppUpdateState>(BASE);
}

export function fetchAppUpdateRun(client: ApiClient): Promise<AppUpdateRunResponse> {
  return client.getJson<AppUpdateRunResponse>(`${BASE}/run`);
}

export function startAppUpdate(client: ApiClient, targetVersion: string): Promise<AppUpdateStartResponse> {
  return client.postJson<{ target_version: string }, AppUpdateStartResponse>(BASE, {
    target_version: targetVersion,
  });
}

/** The `{code, …}` body of a failed POST, or null when the error carries none. */
export function appUpdateErrorBody(err: unknown): AppUpdateErrorBody | null {
  if (!(err instanceof ApiError)) return null;
  try {
    const body = JSON.parse(err.detail) as unknown;
    if (body && typeof body === "object" && typeof (body as { code?: unknown }).code === "string") {
      return body as AppUpdateErrorBody;
    }
  } catch {
    // not JSON
  }
  return null;
}

/** True while a run still moves (or may still be replaced by a late status file). */
export function runIsActive(run: AppUpdateRun | null | undefined): boolean {
  if (!run) return false;
  return run.result == null || run.derived === true;
}

/** Admin-only; a member never makes the request. */
export function useAppUpdateState(): {
  data: AdminAppUpdateState | undefined;
  isError: boolean;
} {
  const { client } = useAuth();
  const isAdmin = useUser()?.role === "admin";
  const q = useQuery({
    queryKey: APP_UPDATE_STATE_QUERY_KEY,
    queryFn: () => fetchAppUpdateState(client),
    enabled: isAdmin,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });
  return { data: isAdmin ? q.data : undefined, isError: isAdmin && q.isError };
}

export interface AppUpdateRunPoll {
  /** The last answer (kept across failed polls). */
  run: AppUpdateRun | null | undefined;
  /** The last poll failed: Lumogis is probably restarting. */
  reconnecting: boolean;
  /** No answer for APP_UPDATE_LOST_AFTER_MS. */
  lost: boolean;
}

/** Polls `/run` every 3 s while `active`; a network error never stops the poll. */
export function useAppUpdateRun(active: boolean): AppUpdateRunPoll {
  const { client } = useAuth();
  const isAdmin = useUser()?.role === "admin";
  // When the current streak of failed polls began; null while polls succeed.
  const errorSince = useRef<number | null>(null);
  const q = useQuery({
    queryKey: APP_UPDATE_RUN_QUERY_KEY,
    queryFn: async () => {
      try {
        const r = await fetchAppUpdateRun(client);
        errorSince.current = null;
        return r;
      } catch (e) {
        if (errorSince.current === null) errorSince.current = Date.now();
        throw e;
      }
    },
    enabled: isAdmin && active,
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 0,
    refetchInterval: (query) => {
      if (!active) return false;
      const since = errorSince.current;
      const away = since !== null && Date.now() - since >= APP_UPDATE_SLOW_AFTER_MS;
      const derived = query.state.data?.run?.derived === true;
      return away || derived ? APP_UPDATE_SLOW_POLL_MS : APP_UPDATE_POLL_MS;
    },
  });
  const since = errorSince.current;
  return {
    run: isAdmin ? q.data?.run : undefined,
    reconnecting: active && q.isError,
    lost: active && q.isError && since !== null && Date.now() - since >= APP_UPDATE_LOST_AFTER_MS,
  };
}
