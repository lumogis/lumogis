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
export const SIGN_IN_DOC_URL = docUrl("docs/deployment/quickstart.md", "sign-in");
export const KG_DOCS_URL = docUrl("docs/deployment/quickstart.md", "turn-on-the-knowledge-graph");
export const SECURE_ADDRESS_DOCS_URL = docUrl("docs/deployment/remote-access.md", "secure-address-at-home");
export const REMOTE_ACCESS_DOC_URL = docUrl("docs/deployment/remote-access.md");
