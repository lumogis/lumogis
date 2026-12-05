// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pure helpers for "how Lumogis answered" (LUM-1013): the model label under an
// answer, the text of a step, and the long-chat rule. No React, no network.

import type { LumogisContextFit, MessageStep } from "../../api/chat";
import type { ModelDescriptor } from "../../api/models";

/**
 * Which model wrote an answer, for a person: "Local · Llama 3.2" or "Claude · online".
 * `null` when no id is known; the id itself when the catalog does not list it any more.
 */
export function modelLabel(id: string | null | undefined, catalog: readonly ModelDescriptor[]): string | null {
  if (id === null || id === undefined || id === "") return null;
  const found = catalog.find((m) => m.id === id);
  if (found === undefined) return id;
  return found.is_local ? `Local · ${found.label}` : `${found.label} · online`;
}

/** One line of "Searches and tools used". Never shows a tool's arguments or results. */
export function stepText(s: MessageStep): string {
  if (s.kind === "documents") return `${s.label}: ${s.count ?? 0} found`;
  return s.ran === false ? `${s.label} (not run)` : s.label;
}

export type LongChatState = "none" | "near" | "over";

/** Share of the model's history room at which the quiet notice appears. */
export const NEAR_SHARE = 0.85;

/**
 * The notice rule. Only `history_share` counts: `history_dropped` describes this turn's own
 * slice, which a photo or a scoped document chat shrinks, so a drop alone says nothing about
 * the chat.
 */
export function longChatState(fit: LumogisContextFit | undefined): LongChatState {
  if (fit === undefined) return "none";
  if (fit.history_share > 1) return "over";
  if (fit.history_share >= NEAR_SHARE) return "near";
  return "none";
}

const SEVERITY: Record<LongChatState, number> = { none: 0, near: 1, over: 2 };

/** The more severe of two states: the page keeps the worst one seen per chat. */
export function worseState(a: LongChatState, b: LongChatState): LongChatState {
  return SEVERITY[b] > SEVERITY[a] ? b : a;
}

/**
 * True when an answer's steps show a write action that ran (LUM-1014). Asking the question
 * again may make Lumogis do it again, so regenerate, edit-and-resend and Retry ask first.
 */
export function answerRanWrite(m: { steps?: readonly MessageStep[] | null }): boolean {
  return (m.steps ?? []).some((s) => s.write === true && s.ran !== false);
}
