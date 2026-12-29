// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// A share (`/capture#title=&text=&url=` from the "Save to Lumogis" browser button; the same after a
// `?` from older buttons and Android phones that still have the app's old manifest) is shown on the notes page and, once
// the member saves it, opens a new note in the editor, filled in. A shared link goes into the note's text on its own line; the `url` field is not written by new Web notes.

/** Align with capture API caps (`CapturePatchRequest`). */
export const MAX_CAPTURE_TITLE = 256;
export const MAX_CAPTURE_TEXT = 32_000;
export const MAX_CAPTURE_URL = 2048;

export function clampCaptureField(s: string, max: number): string {
  if (s.length <= max) return s;
  return s.slice(0, max);
}

/** Only http(s) — matches create/patch expectations; drops opaque or dangerous schemes. */
export function sanitizeShareTargetUrl(raw: string | null): string {
  if (raw == null) return "";
  const t = raw.trim();
  if (!t) return "";
  const head = t.slice(0, MAX_CAPTURE_URL);
  const m = head.match(/^([a-zA-Z][a-zA-Z0-9+.-]*):/);
  if (!m) return "";
  const scheme = m[1]!.toLowerCase();
  if (scheme !== "http" && scheme !== "https") return "";
  return head;
}

/**
 * The words a share opens a new note with, or `null` when the address holds none. Order: sanitise
 * the URL; clamp the title; clamp the shared text to leave room for the URL when one will be
 * appended, then append it, so the result never exceeds 32 000 characters and the link is never cut.
 */
export function shareSeed(params: URLSearchParams): { title: string; text: string } | null {
  const rawTitle = params.get("title");
  const rawText = params.get("text");
  const url = sanitizeShareTargetUrl(params.get("url"));
  if (!rawTitle && !rawText && !url) return null;

  const title = clampCaptureField(rawTitle ?? "", MAX_CAPTURE_TITLE);
  const body = rawText ?? "";
  let text: string;
  if (url && !body.includes(url)) {
    const room = Math.max(0, MAX_CAPTURE_TEXT - (url.length + 1));
    const head = clampCaptureField(body, room);
    text = head ? `${head}\n${url}` : url;
  } else {
    text = clampCaptureField(body, MAX_CAPTURE_TEXT);
  }
  return { title, text };
}
