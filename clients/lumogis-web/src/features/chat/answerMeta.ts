// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Pure helpers for "how Lumogis answered" (LUM-1013): the model label under an
// answer, the text of a step, and the long-chat rule. No React, no network.

import type { ChatRoute, LumogisContextFit, MessageStep } from "../../api/chat";
import type { ModelDescriptor } from "../../api/models";
import { hiddenCount } from "./cleaned/cleanedWords";
import type { SourceCounts } from "./sourceNames";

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

/** LUM-878: the words behind an answer's house or cloud icon. */
export function routeIconLabel(route: Pick<ChatRoute, "path" | "kept_local_sent">): string {
  if (route.path === "local") return "Answered on this computer";
  if (route.path === "cleaned") return "Answered online, names and numbers hidden";
  return route.kept_local_sent
    ? "Answered online, with something Auto keeps on this computer"
    : "Answered online";
}

function plural(n: number, one: string, many: string): string {
  return n === 1 ? `1 ${one}` : `${n} ${many}`;
}

/**
 * LUM-1037: the one calm line under an answer: where it ran, then whose things it used.
 * "At home · used 2 household items and 1 of yours", "Claude, online", "Online · used 3 of
 * yours". `null` when there is nothing to say (no route, no known model, no sources).
 * `label` is the accessible name: the text, plus the warning words when something Auto keeps
 * on this computer went online (the amber mark itself is decorative).
 *
 * Wording chosen in LUM-1037: 'looked at N files' when no source could be labelled; 'Online'
 * when the catalog has no label (the model id is never shown); the line says 'At home' while
 * the More actions menu keeps 'Answered on this computer' (routeText, LUM-878). One wording
 * for both is a product call; change both here and in routeText together.
 */
export function answerLineText(
  route: ChatRoute | null | undefined,
  model: string | null | undefined,
  catalog: readonly ModelDescriptor[],
  counts: SourceCounts,
): { text: string; label: string } | null {
  const parts: string[] = [];
  if (route != null) {
    if (route.path === "local") parts.push("At home");
    else if (route.path === "cloud") {
      const label = catalog.find((m) => m.id === route.model)?.label;
      parts.push(label !== undefined ? `${label}, online` : "Online");
    } else if (route.path === "cleaned") {
      // The model's name is in "More actions"; here the count matters more (LUM-1127).
      parts.push(`Online, ${hiddenCount(route.hidden_items ?? 0)}`);
    }
  } else if (model !== null && model !== undefined && model !== "") {
    const found = catalog.find((m) => m.id === model);
    if (found !== undefined) parts.push(found.is_local ? "At home" : `${found.label}, online`);
  }
  const { yours, household, other } = counts;
  const web = counts.web ?? 0;
  const webWords = plural(web, "web page", "web pages");
  let used: string | null = null;
  if (household > 0 && yours > 0) {
    used = `used ${plural(household, "household item", "household items")} and ${yours} of yours`;
  } else if (yours > 0) {
    used = `used ${yours} of yours`;
  } else if (household > 0) {
    used = `used ${plural(household, "household item", "household items")}`;
  } else if (other > 0) {
    used = `looked at ${plural(other, "file", "files")}`;
  }
  // LUM-56: web pages join the same phrase; with nothing else it stands alone.
  if (web > 0) used = used === null ? `used ${webWords}` : `${used} and ${webWords}`;
  if (used !== null) parts.push(used);
  if (parts.length === 0) return null;
  const joined = parts.join(" · ");
  const text = joined.charAt(0).toUpperCase() + joined.slice(1);
  const label = route?.kept_local_sent === true ? `${text}, with something Auto keeps on this computer` : text;
  return { text, label };
}

// LUM-878: why an answer was made where it was, one short sentence per reason code
// (`ChatRouteDTO.reasons` in orchestrator/models/api_v1.py). An unknown code shows nothing.
const ROUTE_REASON_TEXT: Record<string, string> = {
  local_first: "Auto starts on this computer.",
  too_long_for_local: "The chat is too long for the model on this computer.",
  "kept_local:email": "It used an email, which Auto keeps on this computer.",
  "kept_local:photo": "It used a photo, which Auto keeps on this computer.",
  "kept_local:history": "This chat used something Auto keeps on this computer.",
  "kept_local:memory": "It used what Lumogis remembers, which Auto keeps on this computer.",
  "kept_local:unlabelled": "It used something Auto keeps on this computer.",
  "kept_local:money": "It used money details, which Auto keeps on this computer.",
  "kept_local:id_document": "It used an ID document, which Auto keeps on this computer.",
  ask_online: "You asked online.",
  approved_cleaned: "You read the text and sent it.",
  named_model: "You picked this model.",
  local_only_policy: "The privacy level keeps this answer on this computer.",
  no_cloud_model: "No online model is set up.",
  privacy_fallback: "The privacy level chose a model on this computer.",
  no_local_model: "There is no model on this computer.",
};

/**
 * LUM-878: the "More actions" line for an answer with a route: "Answered on this computer ·
 * Llama 3.2" or "Answered online · Claude", then the most specific reason (the last one).
 */
export function routeText(
  route: ChatRoute,
  catalog: readonly ModelDescriptor[],
): { where: string; reason: string | null } {
  const name = catalog.find((m) => m.id === route.model)?.label ?? route.model;
  const how =
    route.path === "local"
      ? "Answered on this computer"
      : route.path === "cleaned"
        ? "Answered online, names and numbers hidden"
        : "Answered online";
  const where = `${how} · ${name}`;
  const last = route.reasons[route.reasons.length - 1];
  return { where, reason: last !== undefined ? (ROUTE_REASON_TEXT[last] ?? null) : null };
}

const WEB_RAN = "Searched the web";

/**
 * LUM-56: a web step names the words Core searched for, when it sent any. A ran step reads
 * `Searched the web for "q": 3 used` (or `: nothing found` / `: results not used`); a step
 * that did not run keeps its own label and adds the query in brackets when there is one. The
 * label is Core's; the query is only ever shown as text.
 */
function webStepText(s: MessageStep): string {
  const q = typeof s.query === "string" && s.query !== "" ? s.query : null;
  if (s.ran === false) return q === null ? s.label : `${s.label} ("${q}")`;
  if (q === null) return s.label;
  if (s.label === WEB_RAN) return `${WEB_RAN} for "${q}": ${s.count ?? 0} used`;
  // "Searched the web: nothing found" -> "Searched the web for "q": nothing found"
  return s.label.startsWith(`${WEB_RAN}:`)
    ? `${WEB_RAN} for "${q}":${s.label.slice(WEB_RAN.length + 1)}`
    : `${s.label} ("${q}")`;
}

/** One line of "Searches and tools used". Never shows a tool's arguments or results. */
export function stepText(s: MessageStep): string {
  if (s.kind === "documents") return `${s.label}: ${s.count ?? 0} found`;
  if (s.kind === "web") return webStepText(s);
  // LUM-976: no approval path exists in chat yet, so the line promises none.
  if (s.needs_approval === true) return `${s.label} (not run, needs approval)`;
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
 * True when an answer's steps show a write action that ran (LUM-1014), or one was started and
 * never reported back (LUM-1191). Asking the question again may make Lumogis do it again, so
 * regenerate, edit-and-resend and Retry ask first.
 */
export function answerRanWrite(m: { steps?: readonly MessageStep[] | null; actionStarted?: boolean }): boolean {
  if (m.actionStarted === true) return true;
  return (m.steps ?? []).some((s) => s.write === true && s.ran !== false);
}
