// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Links in a note's own words (LUM-977 step 2b). There is no link field in the editor: a link
// typed into the text is recognised here and shown as a link. Only `http:` and `https:` ever
// become a link; anything else stays plain text.

const MAX_LINKS = 20;

/** Characters a sentence puts after a link without meaning them as part of it. */
const TRAILING_PUNCTUATION = /[.,;:!?)\]}'"»]+$/;

/**
 * Only render a live link for http(s) URLs. The API enforces this scheme allowlist at write
 * time, but this guards older rows or any future bypass: a `javascript:` or `data:` URI is
 * shown as text. (It used to live in the old archive view.)
 */
export function safeHttpUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const scheme = new URL(url).protocol;
    return scheme === "http:" || scheme === "https:" ? url : null;
  } catch {
    return null;
  }
}

/**
 * The http(s) links in `text`, in order of appearance, de-duplicated, at most 20. A trailing
 * full stop, comma or closing bracket belongs to the sentence, not to the link. Bare `www.`
 * words are not links.
 */
export function findLinks(text: string): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const re = /https?:\/\/[^\s<>"']+/gi;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    const candidate = m[0].replace(TRAILING_PUNCTUATION, "");
    const safe = safeHttpUrl(candidate);
    if (!safe || seen.has(safe)) continue;
    seen.add(safe);
    out.push(safe);
    if (out.length >= MAX_LINKS) break;
  }
  return out;
}

/** The host of a link for a card footer ("example.com"); the whole text when it does not parse. */
export function linkHost(url: string): string {
  try {
    return new URL(url).host.replace(/^www\./i, "");
  } catch {
    return url;
  }
}
