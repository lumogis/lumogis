// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import type { AuditEntry } from "../api/audit";

function looksLikeJson(s: string): boolean {
  const t = s.trim();
  return (t.startsWith("{") && t.endsWith("}")) || (t.startsWith("[") && t.endsWith("]"));
}

function tryParseJson(s: string | null | undefined): unknown {
  if (!s?.trim()) return null;
  if (!looksLikeJson(s)) return null;
  try {
    return JSON.parse(s) as unknown;
  } catch {
    return null;
  }
}

function summarizeParsed(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "string") return value;
  if (typeof value !== "object") return String(value);

  const o = value as Record<string, unknown>;
  if (typeof o.message === "string" && o.message.trim()) return o.message.trim();
  if (typeof o.decline_type === "string") {
    return `External call blocked (${o.decline_type.replace(/_/g, " ")})`;
  }
  if (typeof o.error === "string" && o.error.trim()) return o.error.trim();
  if (typeof o.action === "string") return o.action;
  if (typeof o.resource_type === "string" && typeof o.resource_id === "string") {
    return `${o.resource_type} ${o.resource_id}`;
  }
  if ("family_id" in o) {
    const parts: string[] = ["Household context updated"];
    if (typeof o.family_id === "string") parts.push(`(family ${o.family_id.slice(0, 8)}…)`);
    return parts.join(" ");
  }
  const keys = Object.keys(o);
  if (keys.length <= 3) {
    return keys
      .map((k) => {
        const v = o[k];
        if (typeof v === "string" && v.length > 48) return `${k}=…`;
        return `${k}=${String(v)}`;
      })
      .join(", ");
  }
  return null;
}

const SPEAKER_OUTCOMES: Record<string, string> = {
  failed: "didn't work",
  unsure: "not sure it worked",
  left_out: "left alone",
};

/** "Office speaker: Desk lamp, Ceiling light: brightness to 50 percent. Front relay: left alone." */
function summarizeSpeakerRow(row: AuditEntry): string | null {
  const input = tryParseJson(row.input_summary) as { speaker?: unknown } | null;
  const result = tryParseJson(row.result_summary) as { devices?: unknown; approved?: unknown } | null;
  if (typeof input?.speaker !== "string" || !Array.isArray(result?.devices)) return null;

  // Devices with the same outcome share one sentence.
  const byOutcome = new Map<string, string[]>();
  for (const device of result.devices as unknown[]) {
    const d = (device ?? {}) as { name?: unknown; result?: unknown; change?: unknown };
    if (typeof d.name !== "string" || typeof d.result !== "string") return null;
    const done = typeof d.change === "string" && d.change ? d.change : "switched";
    const outcome = d.result === "done" ? done : SPEAKER_OUTCOMES[d.result];
    if (!outcome) return null;
    byOutcome.set(outcome, [...(byOutcome.get(outcome) ?? []), d.name]);
  }
  if (byOutcome.size === 0) return null;

  const sentences = [...byOutcome].map(([outcome, names]) => `${names.join(", ")}: ${outcome}.`);
  if (result.approved === true) sentences.push("Approved on a phone.");
  const speaker = /speaker$/i.test(input.speaker) ? input.speaker : `${input.speaker} speaker`;
  return `${speaker.trim()}: ${sentences.join(" ")}`;
}

/** Human-readable one-line summary for audit table cells (not raw JSON dumps). */
export function auditEntrySummary(row: AuditEntry): string {
  // Before the description, which every row has.
  if (row.action_name === "speaker_device_switched") {
    const summary = summarizeSpeakerRow(row);
    if (summary) return summary;
  }
  if (row.description?.trim() && !looksLikeJson(row.description)) {
    return row.description.trim();
  }

  for (const field of [row.result_summary, row.input_summary]) {
    if (!field?.trim()) continue;
    if (!looksLikeJson(field)) return field.trim();
    const parsed = tryParseJson(field);
    const summary = summarizeParsed(parsed);
    if (summary) return summary;
  }

  if (row.action_name?.trim()) return row.action_name.replace(/_/g, " ");
  if (row.event_type?.trim()) return row.event_type.replace(/\./g, " · ");
  return "Activity recorded";
}

/** Raw payload for expandable audit detail rows. */
export function auditEntryRawPayload(row: AuditEntry): string | null {
  const parts: string[] = [];
  if (row.input_summary?.trim()) parts.push(`input: ${row.input_summary.trim()}`);
  if (row.result_summary?.trim()) parts.push(`result: ${row.result_summary.trim()}`);
  if (parts.length === 0) return null;
  return parts.join("\n");
}
