// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// "What went online" (LUM-1038): the only place the member-facing sentences are built.
// Pure functions of the API response and the model catalog; no React, no network.
//
// Honesty boundary: nothing here says "your documents stayed at home". Core records what was
// sent WITH a question, not what an online model looks up in your Lumogis while answering,
// so a week with an online question never claims more than "chat questions" and "sent with".

import type {
  HouseholdOnlineActivityResponse,
  OnlineActivityResponse,
} from "../../api/onlineActivity";
import type { ModelDescriptor } from "../../api/models";

/** What a piece of a question was, in words (`DataClass` in orchestrator/services/routing.py). */
export const KIND_WORDS: Record<string, string> = {
  history: "earlier messages of the chat",
  history_kept_local: "earlier messages that used something kept on this computer",
  instructions: "your instructions for answers",
  library: "parts of your documents",
  attachment_text: "text from an attached file",
  photo: "a photo",
  email: "an email",
  memory: "something Lumogis remembers",
  money: "a money document",
  id_document: "an ID document",
  unlabelled: "something from an add-on",
  tool_result: "a result from a Lumogis tool",
  web: "results from a web search",
};

/** The friendly model name, or the raw id when the catalog does not list it. */
function nameOf(id: string, catalog: readonly ModelDescriptor[]): string {
  return catalog.find((m) => m.id === id)?.label ?? id;
}

function joinAnd(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** "Mon 14 Dec", in the zone the weeks were counted in. */
export function shortDate(iso: string, timeZone: string): string {
  let parts: Intl.DateTimeFormatPart[];
  try {
    parts = new Intl.DateTimeFormat("en-GB", {
      weekday: "short",
      day: "numeric",
      month: "short",
      timeZone,
    }).formatToParts(new Date(iso));
  } catch {
    parts = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short" }).formatToParts(
      new Date(iso),
    );
  }
  const get = (t: string): string => parts.find((p) => p.type === t)?.value ?? "";
  return `${get("weekday")} ${get("day")} ${get("month")}`;
}

export function headline(resp: OnlineActivityResponse, catalog: readonly ModelDescriptor[]): string {
  const prefix = resp.week === 1 ? "Last week" : "This week so far";
  const total = resp.online_questions + resp.local_questions;
  if (total === 0) {
    return resp.week === 1 ? "Last week you didn't ask Lumogis anything in chat." : "No questions yet this week.";
  }
  if (resp.online_questions === 0) {
    return `${prefix} none of your chat questions went to an online AI model.`;
  }
  const label = (m: string): string => nameOf(m, catalog) || "an unnamed model";
  if (resp.by_model.length === 1) {
    return `${prefix} ${resp.online_questions} of your questions went to ${label(resp.by_model[0].model)} (online).`;
  }
  const parts = resp.by_model.map((m) => `${m.questions} to ${label(m.model)}`);
  return `${prefix} ${resp.online_questions} of your questions went online: ${parts.join(", ")}.`;
}

/** How many went as text the member had checked (LUM-1128); null when none did. */
export function cleanedLine(resp: OnlineActivityResponse): string | null {
  const n = resp.cleaned_questions ?? 0;
  if (n <= 0) return null;
  const how = "went as text you had checked, with names and numbers hidden.";
  if (n < resp.online_questions) return `Of the online questions, ${n} ${how}`;
  return n === 1 ? `The online question ${how}` : `All online questions ${how}`;
}

export function localLine(resp: OnlineActivityResponse): string | null {
  if (resp.local_questions === 0 || resp.online_questions === 0) return null;
  return resp.local_questions === 1
    ? "The other one was answered on this computer."
    : `The other ${resp.local_questions} were answered on this computer.`;
}

export function sentWithLine(resp: OnlineActivityResponse): string | null {
  if (resp.kinds.length === 0) return null;
  const parts = resp.kinds.map((k) => `${KIND_WORDS[k.kind] ?? "other pieces"} (${k.questions})`);
  return `Sent with them: ${parts.join(", ")}.`;
}

export function lookupLine(resp: OnlineActivityResponse, catalog: readonly ModelDescriptor[]): string | null {
  if (resp.lookup_models.length === 0) return null;
  const names = joinAnd(resp.lookup_models.map((m) => nameOf(m, catalog)));
  return `${names} can also look things up in your Lumogis while answering, such as your documents. What they look up is not counted here.`;
}

/** Page reads are not recorded per member (ADR 343 §3: the page says what it does not record). */
export const NOTE_PAGES_NOT_COUNTED =
  "Pages Lumogis reads behind links saved in your notes are not counted here.";

export function otherLine(resp: OnlineActivityResponse): string | null {
  const n = resp.other_online;
  if (n <= 0) return null;
  const where = "not in a chat listed here: from other apps, temporary chats, chats you have deleted, or questions you asked again after an error.";
  return n === 1 ? `One more is ${where}` : `${n} more are ${where}`;
}

export function recordedSinceLine(resp: OnlineActivityResponse): string | null {
  if (resp.recorded_since === null) return null;
  if (!(Date.parse(resp.recorded_since) > Date.parse(resp.week_start))) return null;
  return `Lumogis has kept this record since ${shortDate(resp.recorded_since, resp.timezone)}. Questions before then are not counted.`;
}

export function connectedAppLine(resp: OnlineActivityResponse): string | null {
  if (resp.connected_app_last_used_at === null) return null;
  return `A connected AI app last used your Lumogis on ${shortDate(resp.connected_app_last_used_at, resp.timezone)}. What it sends online is up to that app.`;
}

export function backgroundLines(resp: OnlineActivityResponse, catalog: readonly ModelDescriptor[]): string[] {
  return resp.background_online.map((b) => {
    const name = nameOf(b.model, catalog);
    return b.task === "signal_enrichment"
      ? `Lumogis may also use ${name} online to summarise the feeds and pages it follows.`
      : `Lumogis may also use ${name} online to find links in memories that connected AI apps add.`;
  });
}

const CHECK_WORDS: Record<string, string> = {
  lookups: "which models can look things up",
  connected_apps: "connected AI apps",
  background: "background tasks",
};

export function checksFailedLine(resp: OnlineActivityResponse): string | null {
  if (resp.checks_failed.length === 0) return null;
  return `Lumogis couldn't check ${resp.checks_failed.map((c) => CHECK_WORDS[c] ?? c).join(", ")} this time.`;
}

export function zoneLine(resp: Pick<OnlineActivityResponse, "timezone">): string {
  return `Weeks run Monday to Sunday (${resp.timezone}). Lumogis shows this week and last week only.`;
}

/** Shown (with a link to Settings → Notifications) until the member has saved a zone. */
export const UTC_WEEKS_NOTE = "The Monday notification uses UTC weeks until you set your time zone.";

export function zoneNote(resp: Pick<OnlineActivityResponse, "timezone_source">): string | null {
  return resp.timezone_source === "saved" ? null : UTC_WEEKS_NOTE;
}

export function adminSeesLine(): string {
  return "Your household admin can see how many of your questions went online, to which models, and how many had names and numbers hidden, but not the questions themselves. An admin can also download your data.";
}

export function householdHeaderLine(resp: Pick<HouseholdOnlineActivityResponse, "timezone" | "timezone_source">): string {
  const zone = resp.timezone_source === "utc" ? "UTC: no time zone was found" : resp.timezone;
  return `This page shows how many questions went online, not which ones: no questions, chat names or times. Weeks run in your time zone (${zone}).`;
}

/** The label a member row carries in the household table. */
export function memberName(label: string | null): string {
  return label ?? "A member";
}
