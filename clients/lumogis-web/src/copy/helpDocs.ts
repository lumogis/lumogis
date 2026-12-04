// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// LUM-1009 — where each page's (i) sends you for more. Kept out of help.ts: every value
// there is prose and tests/design/helpCopy.test.ts checks its style; a URL there would
// fail it. Every URL is a literal docUrl() call, so tests/docs/userDocs.test.ts resolves
// each file and heading. A page with no closer doc falls back to the help start page.

import { HELP_START_URL, KG_DOCS_URL, SECURE_ADDRESS_DOCS_URL, docUrl } from "./docLinks";

const FIRST_STEPS = docUrl("docs/help.md", "first-steps");

/** Page key (a `help.ts` page, or a routed page) → its docs page. */
export const PAGE_DOCS: Readonly<Record<string, string>> = {
  chat: FIRST_STEPS,
  documentChat: FIRST_STEPS,
  search: FIRST_STEPS,
  library: FIRST_STEPS,
  capture: FIRST_STEPS,
  approvals: FIRST_STEPS,
  emailInbox: FIRST_STEPS,
  emailAttachments: FIRST_STEPS,
  sources: FIRST_STEPS,
  entities: docUrl("docs/guides/what-lumogis-knows.md"),
  homeAddress: SECURE_ADDRESS_DOCS_URL,
  phone: docUrl("docs/help.md", "phones-and-other-devices"),
  instructions: docUrl("docs/guides/what-lumogis-knows.md", "personal-instructions"),
  health: docUrl("docs/guides/backup-restore.md"),
  connections: docUrl("docs/guides/connector-credentials.md"),
  knowledgeGraph: KG_DOCS_URL,
  diagnostics: docUrl("docs/guides/troubleshooting.md"),
  privacy: docUrl("TELEMETRY.md"),
  aiServices: docUrl("TELEMETRY.md"),
};

/** The docs link for a page; the help start page when the page has no closer one. */
export function pageDocs(key: string): string {
  return PAGE_DOCS[key] ?? HELP_START_URL;
}
