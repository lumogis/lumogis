// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — where each page's (i) sends you for more. Kept out of help.ts: every value
// there is prose and tests/design/helpCopy.test.ts checks its style; a URL there would
// fail it. Every URL is a literal docUrl() call, so tests/docs/userDocs.test.ts resolves
// each file and heading. A page with no closer doc falls back to the help start page.

import { BROWSER_SEARCH_DOC_URL, HELP_START_URL, HOME_ASSISTANT_DOCS_URL, KG_DOCS_URL, SECURE_ADDRESS_DOCS_URL, TEXT_CLEANER_DOCS_URL, WEB_SEARCH_DOCS_URL, docUrl } from "./docLinks";

const FIRST_STEPS = docUrl("docs/help.md", "first-steps");

/** Page key (a `help.ts` page, or a routed page) → its docs page. */
export const PAGE_DOCS: Readonly<Record<string, string>> = {
  chat: FIRST_STEPS,
  search: FIRST_STEPS,
  library: FIRST_STEPS,
  capture: FIRST_STEPS,
  reminders: docUrl("docs/guides/reminders.md"),
  today: docUrl("docs/guides/morning-message.md"),
  approvals: FIRST_STEPS,
  lists: docUrl("docs/guides/home-assistant.md", "shared-lists"),
  emailInbox: FIRST_STEPS,
  emailAttachments: FIRST_STEPS,
  emailSorted: FIRST_STEPS,
  calendar: docUrl("docs/guides/calendar.md"),
  feeds: FIRST_STEPS,
  paperless: FIRST_STEPS,
  entities: docUrl("docs/guides/what-lumogis-knows.md"),
  map: docUrl("docs/guides/what-lumogis-knows.md", "the-map"),
  homeAddress: SECURE_ADDRESS_DOCS_URL,
  phone: docUrl("docs/help.md", "phones-and-other-devices"),
  browser: BROWSER_SEARCH_DOC_URL,
  facts: docUrl("docs/guides/what-lumogis-knows.md"),
  instructions: docUrl("docs/guides/what-lumogis-knows.md", "personal-instructions"),
  health: docUrl("docs/guides/backup-restore.md"),
  familyFolder: docUrl("docs/guides/backup-restore.md"),
  connections: docUrl("docs/guides/connector-credentials.md"),
  knowledgeGraph: KG_DOCS_URL,
  webSearch: WEB_SEARCH_DOCS_URL,
  homeAssistant: HOME_ASSISTANT_DOCS_URL,
  textCleaner: TEXT_CLEANER_DOCS_URL,
  diagnostics: docUrl("docs/guides/troubleshooting.md"),
  models: docUrl("TELEMETRY.md"),
  privacy: docUrl("TELEMETRY.md"),
  online: docUrl("docs/guides/what-lumogis-knows.md", "what-went-online"),
};

/** The docs link for a page; the help start page when the page has no closer one. */
export function pageDocs(key: string): string {
  return PAGE_DOCS[key] ?? HELP_START_URL;
}
