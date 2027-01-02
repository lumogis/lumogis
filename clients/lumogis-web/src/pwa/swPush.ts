// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Phase 4D — pure helpers for Web Push payload + notification click targets.
// Used from `sw.ts` (no network, no Cache Storage, no secrets in logs).
//

/** Default copy when payload is missing or unusable (must stay generic). */
export const PUSH_FALLBACK_TITLE = "Lumogis";
export const PUSH_FALLBACK_BODY = "Lumogis has an update";
export const PUSH_FALLBACK_TAG = "lumogis-update";

const MAX_TITLE_CHARS = 120;
const MAX_BODY_CHARS = 240;
const MAX_TAG_CHARS = 64;

/** Same-origin in-app routes only (exact path; no query/hash, bar `QUERY_ALLOWED` below). */
export const NOTIFICATION_ALLOWED_PATHS = [
  "/",
  "/chat",
  "/approvals",
  "/me/notifications",
  // LUM-993: the new address; /me/notifications still redirects to it.
  "/settings/notifications",
  // LUM-648: needs-you / morning-brief pushes deep-link to the email surface.
  "/email",
  // LUM-1143: a reminder that rang.
  "/reminders",
  // LUM-950: the morning message.
  "/today",
  // LUM-1038: the Monday "what went online" push opens that page, in the weeks it counted.
  "/settings/online",
  // A speaker's messages: the member's own page, and the admin's Home Assistant page.
  "/settings/speakers",
  "/settings/home-assistant",
] as const;

/** A speaker's approval request: `/speaker/<uuid>` and nothing after it. */
const SPEAKER_REQUEST_PATH = /^\/speaker\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/iu;

/** The one path that keeps a query, and only these keys with these shapes (LUM-1038, D12). */
const QUERY_PATH = "/settings/online";
const TZ_SHAPE = /^[A-Za-z0-9_+\-/]{1,64}$/u;

function allowedQuery(raw: string): string {
  const q = raw.split("#", 1)[0]!.split("?").slice(1).join("?");
  const params = new URLSearchParams(q);
  const out = new URLSearchParams();
  const week = params.get("week");
  if (week === "0" || week === "1") out.set("week", week);
  const tz = params.get("tz");
  if (tz !== null && TZ_SHAPE.test(tz)) out.set("tz", tz);
  const text = out.toString();
  return text === "" ? "" : `?${text}`;
}

const ALLOWED = new Set<string>(NOTIFICATION_ALLOWED_PATHS);

function truncate(s: string, max: number): string {
  if (s.length <= max) return s;
  return s.slice(0, max);
}

/**
 * Strip query/hash, reject absolute or scheme URLs, allow only exact allowlisted paths and one request page.
 * Returns a path starting with "/" safe for `new URL(path, origin)`.
 */
export function sanitizeNotificationClickUrl(raw: string | undefined | null): string {
  if (raw == null || typeof raw !== "string") return "/";

  const trimmed = raw.trim();
  if (trimmed === "") return "/";

  const lower = trimmed.toLowerCase();
  if (lower.startsWith("javascript:") || lower.startsWith("data:")) return "/";

  if (trimmed.includes("://")) return "/";
  if (trimmed.startsWith("//")) return "/";

  if (!trimmed.startsWith("/")) return "/";

  const pathOnly = trimmed.split(/[?#]/u, 1)[0] ?? "/";
  const noTrail =
    pathOnly.length > 1 ? pathOnly.replace(/\/+$/u, "") || "/" : pathOnly;

  if (!ALLOWED.has(noTrail) && !SPEAKER_REQUEST_PATH.test(noTrail)) return "/";
  if (noTrail === QUERY_PATH) return `${noTrail}${allowedQuery(trimmed)}`;
  return noTrail;
}

export type NormalizedPushPayload = {
  title: string;
  body: string;
  tag: string;
  /** Sanitized path for `notification.data.url` and showNotification options. */
  targetPath: string;
};

/**
 * Parse decrypted push JSON (unknown shape). Unknown fields ignored.
 * Uses generic defaults when parsing fails or values are malformed.
 */
export function normalizePushPayloadFromJson(parsed: unknown): NormalizedPushPayload {
  const defaults: NormalizedPushPayload = {
    title: PUSH_FALLBACK_TITLE,
    body: PUSH_FALLBACK_BODY,
    tag: PUSH_FALLBACK_TAG,
    targetPath: "/",
  };

  if (parsed === null || typeof parsed !== "object") {
    return defaults;
  }

  const o = parsed as Record<string, unknown>;

  let title = PUSH_FALLBACK_TITLE;
  if (typeof o.title === "string" && o.title.trim() !== "") {
    title = truncate(o.title.trim(), MAX_TITLE_CHARS);
  }

  let body = PUSH_FALLBACK_BODY;
  if (typeof o.body === "string" && o.body.trim() !== "") {
    body = truncate(o.body.trim(), MAX_BODY_CHARS);
  }

  const targetPath =
    typeof o.url === "string" ? sanitizeNotificationClickUrl(o.url) : "/";

  // A tag replaces the notification on screen with the same one, so a later push
  // must not take a speaker's request off the phone.
  let tag = SPEAKER_REQUEST_PATH.test(targetPath)
    ? targetPath.slice(1).replace("/", "-")
    : PUSH_FALLBACK_TAG;
  if (typeof o.tag === "string" && o.tag.trim() !== "") {
    tag = truncate(o.tag.trim(), MAX_TAG_CHARS);
  }

  return {
    title,
    body,
    tag,
    targetPath,
  };
}
