// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

/** Longest selection the bookmark passes on, to keep the address within what browsers take. */
const MAX_SELECTION = 4000;

/**
 * The "Save to Lumogis" bookmark (LUM-978): opens this Lumogis' `/capture` in a small window with
 * the current page's link, title and selected text. It reads nothing else and sends nothing itself.
 * The words follow a `#`, so they stay in the browser: no server log holds them and no server's limit
 * on the length of an address applies.
 */
export function bookmarkletHref(origin: string): string {
  return (
    "javascript:(()=>{const e=encodeURIComponent," +
    `s=String(getSelection()||'').slice(0,${MAX_SELECTION}).replace(/[\\ud800-\\udbff]$/,'');` +
    `window.open(${JSON.stringify(origin)}+'/capture#url='+e(location.href)+'&title='+e(document.title)` +
    "+(s?'&text='+e(s):''),'lumogis','width=520,height=680')})()"
  );
}
