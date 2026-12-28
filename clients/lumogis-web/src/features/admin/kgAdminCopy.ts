// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-960 — every visible word for the knowledge graph admin sections (review
// queue, fine-tuning, background checks). The server's own `description` and
// `violation.detail` strings are never rendered: they say "entity" and
// "visualization", which the vocabulary rule bans for every audience.
//
// Settings the server lists but this page leaves out, because nothing honours
// them where the page would show them (wiring or removing them is open
// knowledge-graph quality work):
//   - entity_promote_on_mention_count, decay_half_life_mentions,
//     decay_half_life_discussed_in: no code reads them.
//   - dedup_cron_hour_utc: read only by Core's scheduler (graph off or in Core);
//     the graph service runs its weekly job on Sunday at 04:00 UTC regardless.
// Do not "fix" the omission by adding them here.

import type { UserRow } from "../_shared/UserPicker";

export interface KgSettingCopy {
  label: string;
  help: string;
  /** Shown only when the graph is running (not `disabled`). */
  graphOnly: boolean;
  min: number;
  max?: number;
  step: number;
}

/** The allowlist of settings the page shows, in display order. Bounds mirror `_SETTING_RANGES` in orchestrator/routes/admin.py. */
export const KG_SETTING_COPY: Record<string, KgSettingCopy> = {
  entity_quality_lower: {
    label: "Drop new entries scoring below",
    help: "Entries Lumogis rates below this are thrown away.",
    graphOnly: false,
    min: 0,
    max: 1,
    step: 0.05,
  },
  entity_quality_upper: {
    label: "Ask about new entries scoring below",
    help: "Entries rated between the two numbers wait for your decision.",
    graphOnly: false,
    min: 0,
    max: 1,
    step: 0.05,
  },
  graph_edge_quality_threshold: {
    label: "Hide links weaker than",
    help: "Links rated below this stay out of graph answers.",
    graphOnly: true,
    min: 0,
    max: 1,
    step: 0.05,
  },
  graph_cooccurrence_threshold: {
    label: "Link two entries after they appear together this many times",
    help: "A higher number means fewer, firmer links.",
    graphOnly: true,
    min: 1,
    step: 1,
  },
  graph_min_mention_count: {
    label: "Leave out entries mentioned fewer times than",
    help: "Entries mentioned this rarely stay out of graph answers.",
    graphOnly: true,
    min: 1,
    step: 1,
  },
  graph_max_cooccurrence_pairs: {
    label: "Most links written per document",
    help: "Stops one very long document from writing thousands of links.",
    graphOnly: true,
    min: 1,
    step: 1,
  },
  decay_half_life_relates_to: {
    label: "Days until a link counts half",
    help: "Links that are not seen again fade over this many days.",
    graphOnly: true,
    min: 1,
    step: 1,
  },
};

/** The first number ("drop below") must be lower than the second ("ask below"). */
export function qualityOrderProblem(lower: number, upper: number): string | null {
  return lower >= upper ? "The first number must be lower than the second." : null;
}

export function ruleSentence(rule: string): string {
  switch (rule) {
    case "person_name_required":
      return "A person entry has no name.";
    case "organisation_name_required":
      return "An organisation entry has no name.";
    case "no_self_loop":
      return "An entry lists itself as its own source.";
    case "valid_edge_type":
      return "An entry has a link of an unknown kind.";
    default:
      return "Something about an entry looks wrong.";
  }
}

/**
 * Who owns a waiting entry. Empty when the members list is not there (loading,
 * failed, or sign-in is off and nothing real is listed), so no line is shown.
 */
export function ownerLabel(userId: string, users: readonly UserRow[] | undefined): string {
  if (!users || users.length === 0) return "";
  if (userId === "default") return "From before sign-in was on";
  const hit = users.find((u) => u.id === userId);
  return hit ? hit.email : "From a member";
}

export const DECIDE_CODES = {
  sharing_differs:
    "One of these entries is shared with the household. Merge them from the entry page.",
  not_personal: "Only a member's own entries can be merged here.",
  entry_busy: "The member is editing one of these entries. Try again in a moment.",
} as const;

export const DECIDE_STATUSES = {
  403: "Admin role required.",
  404: "Someone already decided this one.",
} as const;

export function mentionedPhrase(count: number): string {
  return count === 1 ? "mentioned once" : `mentioned ${count} times`;
}
