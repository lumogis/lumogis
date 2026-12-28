// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// One plain sentence from any API error (LUM-1016). Never server text, unless a
// caller opts in with `trustServerMessage` (the two shared-items views and
// un-sharing a chat, whose routes return sentences written for people). The raw
// text goes into `details`, which `ErrorDetails` shows to admins only.
//
// Call it in event handlers, `onError` callbacks and `catch` blocks and keep the
// result in state. Do not call it bare in a render body: `details` pretty-prints.

import { ApiError } from "@/api/client";

export interface DescribedError {
  /** One or two plain sentences. Never server text (unless trustServerMessage). */
  message: string;
  /** Raw details for admins, at most 2000 characters. null for non-errors. */
  details: string | null;
  code: string | null;
  /** 0 = could not reach Lumogis. */
  status: number | null;
}

export interface DescribeOptions {
  /** Verb phrase: "save the mailbox" gives "Lumogis couldn't save the mailbox." before the status sentence. */
  action?: string;
  /** Page copy keyed on errorCodeOf(err). Wins over every other source of copy. */
  codes?: Readonly<Record<string, string>>;
  /** Page copy keyed on HTTP status. Wins over the shared status table. */
  statuses?: Readonly<Partial<Record<number, string>>>;
  /** Use a human-written detail.message / message from the body when present. */
  trustServerMessage?: boolean;
}

export const NETWORK_ERROR_COPY = "Lumogis can't be reached. Check your connection and try again.";
const GENERIC_COPY = "Something went wrong. Try again.";
const DETAILS_MAX = 2000;

/** The shared status table. Exported for tests. */
export const STATUS_COPY = {
  network: NETWORK_ERROR_COPY,
  400: "Check what you entered and try again.",
  422: "Check what you entered and try again.",
  401: "Your sign-in has ended. Sign in again.",
  403: "You don't have permission to do that.",
  404: "That isn't there any more. Reload the page.",
  408: "Lumogis took too long to answer. Try again.",
  504: "Lumogis took too long to answer. Try again.",
  409: "Something changed at the same time. Reload and try again.",
  413: "That is too large.",
  429: "Too many tries. Wait a minute and try again.",
  503: "Part of Lumogis is starting or unavailable. Try again in a minute.",
  server: "Something went wrong on Lumogis's side. Try again.",
  other: GENERIC_COPY,
} as const;

/** Codes whose copy is the same wherever they appear. Feature codes stay in their mappers. */
export const SHARED_CODES: Readonly<Record<string, string>> = {
  busy: "Lumogis is already doing that. Wait for it to finish, then try again.",
};

export function statusSentence(status: number | null): string {
  if (status === null) return STATUS_COPY.other;
  if (status === 0) return STATUS_COPY.network;
  const row = (STATUS_COPY as Record<string, string>)[String(status)];
  if (row !== undefined) return row;
  if (status >= 500) return STATUS_COPY.server;
  return STATUS_COPY.other;
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

function asRecord(v: unknown): Record<string, unknown> | null {
  return v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

const BARE_CODE = /^[a-z][a-z0-9_]{1,63}$/;

export function errorCodeOf(err: unknown): string | null {
  try {
    if (!(err instanceof ApiError)) return null;
    if (typeof err.code === "string" && err.code) return err.code;
    const detail = err.detail;
    if (typeof detail !== "string") return null;
    const body = asRecord(parseJson(detail));
    if (body) {
      if (typeof body.error === "string" && body.error) return body.error;
      const inner = asRecord(body.detail);
      if (inner) {
        if (typeof inner.error === "string" && inner.error) return inner.error;
        if (typeof inner.code === "string" && inner.code) return inner.code;
      }
    }
    return BARE_CODE.test(detail) ? detail : null;
  } catch {
    return null;
  }
}

function serverMessage(detail: string): string | null {
  const body = asRecord(parseJson(detail));
  if (!body) return null;
  const inner = asRecord(body.detail);
  const candidates = [inner?.message, body.message];
  for (const c of candidates) {
    if (typeof c === "string" && c.trim()) return c.trim();
  }
  return null;
}

function buildDetails(status: number, code: string | null, detail: string): string {
  const parsed = parseJson(detail);
  let raw = detail;
  if (parsed !== undefined && parsed !== null && typeof parsed === "object") {
    try {
      raw = JSON.stringify(parsed, null, 2);
    } catch {
      raw = detail;
    }
  }
  const lines = [`HTTP ${status}`];
  if (code) lines.push(`code: ${code}`);
  lines.push(raw);
  const out = lines.join("\n");
  return out.length > DETAILS_MAX ? `${out.slice(0, DETAILS_MAX - 1)}…` : out;
}

export function describeError(err: unknown, opts: DescribeOptions = {}): DescribedError {
  try {
    return describeInner(err, opts);
  } catch {
    return { message: GENERIC_COPY, details: null, code: null, status: null };
  }
}

function prefixed(action: string | undefined, sentence: string): string {
  if (!action) return sentence;
  // "Lumogis couldn't X. Lumogis can't be reached." repeats the name: say it once.
  if (sentence === NETWORK_ERROR_COPY) return `Lumogis couldn't ${action}. Check your connection and try again.`;
  return `Lumogis couldn't ${action}. ${sentence}`;
}

function describeInner(err: unknown, opts: DescribeOptions): DescribedError {
  if (err instanceof ApiError) {
    const code = errorCodeOf(err);
    const status = err.status;
    const details = buildDetails(status, code, typeof err.detail === "string" ? err.detail : "");
    const base = { details, code, status };
    if (code && opts.codes && Object.prototype.hasOwnProperty.call(opts.codes, code)) {
      return { ...base, message: opts.codes[code] as string };
    }
    if (code && Object.prototype.hasOwnProperty.call(SHARED_CODES, code)) {
      return { ...base, message: SHARED_CODES[code] as string };
    }
    if (opts.trustServerMessage) {
      const m = serverMessage(err.detail);
      if (m) return { ...base, message: m };
    }
    const own = opts.statuses?.[status];
    if (own) return { ...base, message: own };
    return { ...base, message: prefixed(opts.action, statusSentence(status)) };
  }
  if (err instanceof TypeError) {
    return {
      message: prefixed(opts.action, NETWORK_ERROR_COPY),
      details: `${err.name}: ${err.message}`,
      code: null,
      status: 0,
    };
  }
  if (err instanceof Error) {
    return {
      message: prefixed(opts.action, GENERIC_COPY),
      details: `${err.name}: ${err.message}`,
      code: null,
      status: null,
    };
  }
  return { message: prefixed(opts.action, GENERIC_COPY), details: null, code: null, status: null };
}
