// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-981 — first-admin setup. Two public routes (no credential):
//   GET  /api/v1/setup/status → { needs_setup: boolean }
//   POST /api/v1/setup/claim  → LoginResponse + the refresh cookie
// Never answer "needs setup" from /api/v1/auth/me (Lumogis Search reads that route).

import type { LoginResponse } from "./auth";
import type { components } from "./generated/openapi";

/** The start-up AI model download (LUM-1009): roles, bytes and a time; never a model name. */
export type ModelDownload = components["schemas"]["ModelDownloadStatus"];
export type ModelDownloadItem = components["schemas"]["ModelDownloadItem"];

/** `unreachable` is "Core did not answer properly" (still starting): never the sign-in form. */
export type SetupStatus = "needed" | "not_needed" | "unreachable";

/** A hung Core must not leave the boot splash up forever; the caller re-asks. */
export const SETUP_STATUS_TIMEOUT_MS = 5000;

export async function getSetupStatus(): Promise<SetupStatus> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), SETUP_STATUS_TIMEOUT_MS);
  try {
    const res = await fetch("/api/v1/setup/status", {
      method: "GET",
      cache: "no-store",
      signal: controller.signal,
    });
    // An older Core has no such route: there is nothing to set up.
    if (res.status === 404) return "not_needed";
    if (!res.ok) return "unreachable";
    const body = (await res.json()) as { needs_setup?: unknown };
    if (typeof body.needs_setup !== "boolean") return "unreachable";
    return body.needs_setup ? "needed" : "not_needed";
  } catch {
    return "unreachable"; // network error, timeout, or a non-JSON body
  } finally {
    clearTimeout(timer);
  }
}

const DOWNLOAD_STATES: readonly string[] = [
  "checking",
  "waiting_for_ollama",
  "downloading",
  "ready",
  "failed",
];
const ITEM_STATES: readonly string[] = ["waiting", "checking", "downloading", "ready", "failed"];

function isCount(v: unknown): v is number | null | undefined {
  return v === null || v === undefined || (Number.isInteger(v) && (v as number) >= 0);
}

/** A valid block, or null for anything else (an older Core, a bad shape). */
export function parseModelDownload(raw: unknown): ModelDownload | null {
  if (typeof raw !== "object" || raw === null) return null;
  const m = raw as Record<string, unknown>;
  if (typeof m.state !== "string" || !DOWNLOAD_STATES.includes(m.state)) return null;
  if (!isCount(m.seconds_left)) return null;
  const items = m.items ?? [];
  if (!Array.isArray(items)) return null;
  for (const it of items) {
    if (typeof it !== "object" || it === null) return null;
    const i = it as Record<string, unknown>;
    if (i.role !== "search" && i.role !== "chat") return null;
    if (typeof i.state !== "string" || !ITEM_STATES.includes(i.state)) return null;
    if (!isCount(i.bytes_done) || !isCount(i.bytes_total)) return null;
  }
  const reason = m.reason === "disk_full" || m.reason === "other" ? m.reason : null;
  return { ...(m as unknown as ModelDownload), items: items as ModelDownloadItem[], reason };
}

/**
 * The model download block of the public setup status, or null when there is none
 * (an older Core, `OLLAMA_SKIP_WAIT`, a bad answer, a network error).
 */
export async function getModelDownload(): Promise<ModelDownload | null> {
  return parseModelDownload((await readStatusBody())?.models);
}

export type NoLocalModelReason = NonNullable<components["schemas"]["SetupStatus"]["no_local_model"]>;

const NO_LOCAL_MODEL_REASONS: readonly string[] = ["memory", "no_card", "ollama_elsewhere", "operator"];

/** Before setup: why this home will have no local model. `null` when it has one, or unknown. */
export async function getNoLocalModel(): Promise<NoLocalModelReason | null> {
  const reason = (await readStatusBody())?.no_local_model;
  return typeof reason === "string" && NO_LOCAL_MODEL_REASONS.includes(reason)
    ? (reason as NoLocalModelReason)
    : null;
}

/** The public setup status body, or null for any failure. */
async function readStatusBody(): Promise<{ models?: unknown; no_local_model?: unknown } | null> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), SETUP_STATUS_TIMEOUT_MS);
  try {
    const res = await fetch("/api/v1/setup/status", {
      method: "GET",
      cache: "no-store",
      signal: controller.signal,
    });
    if (!res.ok) return null;
    return (await res.json()) as { models?: unknown; no_local_model?: unknown };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export class SetupClaimError extends Error {
  readonly status: number;
  /** The string `detail`, or null (a Pydantic array detail, or no body). */
  readonly detail: string | null;
  /** The parsed JSON body, or null. */
  readonly body: unknown;

  constructor(status: number, detail: string | null, body: unknown) {
    super(detail ?? `setup claim failed (HTTP ${status})`);
    this.name = "SetupClaimError";
    this.status = status;
    this.detail = detail;
    this.body = body;
  }
}

export async function claimSetup(email: string, password: string): Promise<LoginResponse> {
  const res = await fetch("/api/v1/setup/claim", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!res.ok) {
    let body: unknown = null;
    try {
      body = await res.json();
    } catch {
      /* no JSON body */
    }
    const d = (body as { detail?: unknown } | null)?.detail;
    throw new SetupClaimError(res.status, typeof d === "string" ? d : null, body);
  }
  return (await res.json()) as LoginResponse;
}
