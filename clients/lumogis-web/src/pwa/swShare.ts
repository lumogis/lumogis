// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The service worker's half of an Android share (LUM-978, manifest `share_target`): keep what was
// shared on the phone, then open `/capture?share=<id>`, where the page asks before saving it:
// any website can post here, and the request looks the same. When
// Lumogis can't be reached, that address answers with a small page saying the share is kept.

import { storeShare } from "./shareInbox";

export const SHARE_TARGET_PATH = "/capture/share";
const NOTES_PATH = "/capture";

/** How long to wait for Lumogis before saying the share is kept (away from home, a connection hangs). */
const REACH_TIMEOUT_MS = 8000;

function page(title: string, line: string, status: number, link: { href: string; label: string }): Response {
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>${title}</title>
<style>:root{color-scheme:light dark}body{font:1rem/1.5 system-ui,sans-serif;max-width:28rem;margin:20vh auto 0;padding:0 1.5rem}
h1{font-size:1.25rem}a{display:inline-block;padding:.75rem 0;color:inherit}</style></head>
<body><h1>${title}</h1><p>${line}</p><a href="${link.href}">${link.label}</a></body></html>`;
  return new Response(html, { status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
}

async function keepShare(request: Request): Promise<Response> {
  try {
    const id = await storeShare(await request.formData());
    return Response.redirect(new URL(`${NOTES_PATH}?share=${id}`, request.url).href, 303);
  } catch {
    return page("This couldn’t be saved", "Your phone couldn’t keep what you shared. Open Lumogis and add it to a note there.", 500, {
      href: NOTES_PATH,
      label: "Open Lumogis",
    });
  }
}

async function openShare(request: Request, id: string): Promise<Response> {
  try {
    const res = await fetch(request, { signal: AbortSignal.timeout(REACH_TIMEOUT_MS) });
    if (res.status < 500) return res;
  } catch {
    /* unreachable: say so below */
  }
  return page(
    "Saved on this phone",
    "Lumogis can’t be reached right now. The next time you open Lumogis with a connection, open Notes to save what you shared.",
    200,
    { href: `${NOTES_PATH}?share=${encodeURIComponent(id)}`, label: "Try again" },
  );
}

/** The answer to a share request, or `null` for every other request (the browser handles those). */
export function answerShare(request: Request): Promise<Response> | null {
  const url = new URL(request.url);
  if (request.method === "POST" && url.pathname === SHARE_TARGET_PATH) return keepShare(request);
  if (request.method === "GET" && request.mode === "navigate" && url.pathname === NOTES_PATH) {
    const id = url.searchParams.get("share");
    if (id) return openShare(request, id);
  }
  return null;
}
