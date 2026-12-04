// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
//
// The pages the 390 px sweep visits (LUM-1016). Pure data: no imports, so both
// Playwright and Vitest read it. `tests/design/phonePages.test.ts` keeps it equal to
// the SETTINGS list in src/features/settings/settingsNav.ts, so a new Settings page
// cannot join the app without joining the sweep.

/** Every Settings slug, developer pages included (overflow and axe apply to all). */
export const PHONE_SETTINGS_SLUGS: readonly string[] = [
  "profile",
  "instructions",
  "appearance",
  "notifications",
  "phone",
  "email",
  "email-labels",
  "what-matters",
  "sources",
  "connections",
  "ai-services",
  "connected-apps",
  "permissions",
  "privacy",
  "shared",
  "wont-learn",
  "activity",
  "export",
  "members",
  "health",
  "data-check",
  "home-address",
  "system-mail",
  "search-ranking",
  "knowledge-graph",
  "diagnostics",
  "tools",
  "feature-flags",
  "safety",
];

/** The page title (the h1) of each slug, as SETTINGS has it. */
export const PHONE_SETTINGS_TITLES: Readonly<Record<string, string>> = {
  "profile": "Profile",
  "instructions": "How Lumogis answers you",
  "appearance": "Look and feel",
  "notifications": "Notifications",
  "phone": "Phone app",
  "email": "Email accounts",
  "email-labels": "Email labels and rules",
  "what-matters": "What matters to you",
  "sources": "Documents, feeds and pages",
  "connections": "Connected services",
  "ai-services": "AI services",
  "connected-apps": "Connected AI apps",
  "permissions": "What Lumogis may do",
  "privacy": "Online or local AI",
  "shared": "Shared with the household",
  "wont-learn": "Names Lumogis won't learn",
  "activity": "Activity",
  "export": "Download my data",
  "members": "Members and invites",
  "health": "Health and backups",
  "data-check": "Data check",
  "home-address": "Home address",
  "system-mail": "Email Lumogis sends from",
  "search-ranking": "Better search ranking",
  "knowledge-graph": "Knowledge graph",
  "diagnostics": "Diagnostics",
  "tools": "Tools and capabilities",
  "feature-flags": "Feature flags",
  "safety": "Safety test bench",
};

/** Slugs with a Mine / Household switch: also visited at `?view=household`. */
export const PHONE_SCOPED_SLUGS: readonly string[] = [
  "connections",
  "connected-apps",
  "permissions",
  "privacy",
  "shared",
  "activity",
];

/** Slugs whose page is for developers: the banned-word check skips them. */
export const PHONE_DEVELOPER_SLUGS: readonly string[] = [
  "diagnostics",
  "tools",
  "feature-flags",
  "safety",
];

/** Slugs whose page only an admin sees: the "members" glossary words are allowed there. */
export const PHONE_ADMIN_SLUGS: readonly string[] = [
  "members",
  "health",
  "data-check",
  "home-address",
  "system-mail",
  "search-ranking",
  "knowledge-graph",
];

/** The main routes (data routes are served from phoneFixtures.ts). */
export const PHONE_ROUTES: readonly string[] = [
  "/approvals",
  "/entities",
  "/documents",
  "/search",
  "/email",
  "/capture",
  "/settings",
];

/** One entry page and one document page, so the two PageHeader changes are always visited. */
export const PHONE_ENTRY_ID = "ent-phone-0001";
export const PHONE_DOCUMENT_ID = 9001;
