// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1147 — moving mail to another category, the offer for other mail like it, and
// the list of what was sorted in the last 30 days.
import { chunk } from "../features/email/selection";
import { apiErrorFrom, ApiError, type ApiClient } from "./client";
import type { RuleItem } from "./meEmailLabels";

/** The server's limit of mails per move; more are sent in parts. */
export const MAX_MOVE = 200;

export interface MoveResult {
  steps: number[];
  moved: number;
  skipped: string[];
}

export type LikeBy = "sender" | "domain";

export interface LikeMail {
  signal_id: string;
  from_addr: string;
  title: string;
  /** When the mail arrived; not every mailbox says. */
  date: string | null;
  /** It leaves the inbox when moved. */
  files: boolean;
}

export interface LikeResult {
  /** "" = no offer. */
  sender: string;
  domain: string | null;
  future: boolean;
  folder: string | null;
  mails: LikeMail[];
  more: boolean;
  checked: boolean;
}

export interface RecentEntry {
  kind: "moved" | "older" | "auto" | "app" | "cleanup";
  source_id: string;
  state: "open" | "done" | "undoing" | "undone";
  created_at: string;
  mails: number;
  /** A step; not set for a clean-up. */
  id: number | null;
  to: string | null;
  sender: string;
  ask: boolean;
  left: number;
  waiting: number;
  rule: RuleItem | null;
  titles: string[];
  job_id: string | null;
  window: { start: string | null; end: string | null } | null;
}

export interface UndoStepResult {
  undone: number;
  /** Moved on since, left as they are. */
  kept: number;
  rules: RuleItem[];
}

const BASE = "/api/v1/me/email/moves";

export function moveMail(
  client: ApiClient,
  signalIds: string[],
  to: string,
  afterStep?: number,
): Promise<MoveResult> {
  return client.postJson(BASE, {
    signal_ids: signalIds,
    to,
    ...(afterStep === undefined ? {} : { after_step: afterStep }),
  });
}

/** Any number of mails. Stops at the first part that fails; `failed` are those not sent. */
export async function moveInParts(
  client: ApiClient,
  signalIds: string[],
  to: string,
): Promise<MoveResult & { failed: string[] }> {
  const all: MoveResult & { failed: string[] } = { steps: [], moved: 0, skipped: [], failed: [] };
  for (const [i, part] of chunk(signalIds, MAX_MOVE).entries()) {
    try {
      const res = await moveMail(client, part, to);
      all.steps.push(...res.steps);
      all.moved += res.moved;
      all.skipped.push(...res.skipped);
    } catch (err) {
      if (i === 0) throw err;
      all.failed = signalIds.slice(i * MAX_MOVE);
      break;
    }
  }
  return all;
}

export function getRecentlySorted(client: ApiClient): Promise<{ steps: RecentEntry[] }> {
  return client.getJson(`${BASE}/recent`);
}

export function getMailLike(client: ApiClient, stepId: number, by: LikeBy): Promise<LikeResult> {
  return client.getJson(`${BASE}/${stepId}/like?by=${by}`);
}

export function makeMoveRule(
  client: ApiClient,
  stepId: number,
  like: LikeBy,
): Promise<{ rule_id: string }> {
  return client.postJson(`${BASE}/${stepId}/rule`, { like });
}

export function undoStep(client: ApiClient, stepId: number): Promise<UndoStepResult> {
  return client.postJson(`${BASE}/${stepId}/undo`, {});
}

export async function dismissStep(client: ApiClient, stepId: number): Promise<void> {
  // 204: there is no body to read.
  const res = await client.fetch(`${BASE}/${stepId}/dismiss`, { method: "POST" });
  if (!res.ok) throw await apiErrorFrom(res);
}

/** What to tell the user when a move, a rule or an undo is refused. */
export function moveFailure(err: unknown, otherwise: string): string {
  const code = err instanceof ApiError ? err.code : undefined;
  if (code === "rate_limited") return "Too many changes at once. Wait a minute and try again.";
  if (code === "unknown_category") return "That category is turned off or gone. Choose another one.";
  if (code === "too_many_rules") {
    return "You have too many rules. Delete some under Settings, Email, then try again.";
  }
  if (code === "cleanup_active") return "A clean-up is already open for this mailbox.";
  if (code === "no_rule_possible") return "Lumogis can't make a rule for this sender.";
  return otherwise;
}
