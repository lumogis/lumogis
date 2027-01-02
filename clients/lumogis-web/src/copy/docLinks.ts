// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1010 — every link from Lumogis Web into the docs is built here with docUrl().
// tests/docs/userDocs.test.ts checks each one resolves to a file and heading in this repo.

/** Docs as published with the latest public release. To pin links to the running
 *  version later, change this one value (e.g. `blob/v${version}/`) — ADR 289, Revisit conditions. */
export const DOCS_BASE = "https://github.com/lumogis/lumogis/blob/main/";

const PATH_RE = /^[A-Za-z0-9_./-]+$/;
const ANCHOR_RE = /^[a-z0-9_-]+$/;

/** Build a link to a repo doc. `path` is repo-relative (`docs/…`); `anchor` has no `#`.
 *  Pass string literals: the docs test reads every docUrl(...) call in src/. */
export function docUrl(path: string, anchor?: string): string {
  if (!PATH_RE.test(path) || path.startsWith("/") || path.includes("..")) {
    throw new Error(`docUrl: bad path ${JSON.stringify(path)}`);
  }
  if (anchor !== undefined && !ANCHOR_RE.test(anchor)) {
    throw new Error(`docUrl: bad anchor ${JSON.stringify(anchor)}`);
  }
  return DOCS_BASE + path + (anchor ? `#${anchor}` : "");
}

export const HELP_START_URL = docUrl("docs/help.md");
export const GPU_SETUP_DOCS_URL = docUrl("docs/guides/gpu-setup.md", "switch-the-card-on");
export const SIGN_IN_DOC_URL = docUrl("docs/deployment/quickstart.md", "sign-in");
export const KG_DOCS_URL = docUrl("docs/deployment/quickstart.md", "turn-on-the-knowledge-graph");
export const WEB_SEARCH_DOCS_URL = docUrl("docs/deployment/quickstart.md", "turn-on-web-search");
export const HOME_ASSISTANT_DOCS_URL = docUrl("docs/guides/home-assistant.md");
export const TEXT_CLEANER_DOCS_URL = docUrl("docs/deployment/quickstart.md", "turn-on-the-text-cleaner");
export const ONLINE_CLEANED_DOCS_URL = docUrl("docs/guides/online-ai-cleaned.md");
export const SECURE_ADDRESS_DOCS_URL = docUrl("docs/deployment/remote-access.md", "secure-address-at-home");
export const SHARE_IPHONE_DOC_URL = docUrl("docs/guides/share-to-lumogis.md", "iphone-and-ipad");
export const SHARE_BROWSER_DOC_URL = docUrl("docs/guides/share-to-lumogis.md", "computer-browser");
export const BROWSER_SEARCH_DOC_URL = docUrl("docs/guides/browser-search.md");
export const REMOTE_ACCESS_DOC_URL = docUrl("docs/deployment/remote-access.md");
export const PHONE_SETUP_DOC_URL = docUrl("docs/guides/reminders.md", "set-up-your-phone");
export const NTFY_SETUP_DOC_URL = docUrl("docs/guides/reminders.md", "or-with-the-ntfy-app");
