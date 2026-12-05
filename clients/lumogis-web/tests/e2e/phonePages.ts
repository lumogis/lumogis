// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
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
  "models",
  "permissions",
  "shared",
  "wont-learn",
  "activity",
  "export",
  "apps",
  "email",
  "feeds",
  "paperless",
  "connections",
  "connected-apps",
  "knowledge-graph",
  "members",
  "health",
  "home-address",
  "system-mail",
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
  "models": "AI models",
  "permissions": "What Lumogis may do",
  "shared": "Shared with the household",
  "wont-learn": "Names Lumogis won't learn",
  "activity": "Activity",
  "export": "Download my data",
  "apps": "Apps",
  "email": "Email",
  "feeds": "Feeds and web pages",
  "paperless": "Paperless",
  "connections": "Connected services",
  "connected-apps": "Connected AI apps",
  "knowledge-graph": "Knowledge graph",
  "members": "Members and invites",
  "health": "Health and backups",
  "home-address": "Home address",
  "system-mail": "Email Lumogis sends from",
  "diagnostics": "Diagnostics",
  "tools": "Tools and capabilities",
  "feature-flags": "Feature flags",
  "safety": "Safety test bench",
};

/** Slugs with a Mine / Household switch: also visited at `?view=household`. */
export const PHONE_SCOPED_SLUGS: readonly string[] = [
  "permissions",
  "shared",
  "activity",
  "connections",
  "connected-apps",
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
  "apps",
  "members",
  "health",
  "home-address",
  "system-mail",
];

/**
 * LUM-1048: the Settings pages a member with nothing set up sees: every slug minus the admin
 * and developer pages, minus the optional parts without an Add row (Paperless, Knowledge
 * graph). `tests/design/phonePages.test.ts` keeps it equal to `listedGroups()` for that member.
 */
export const PHONE_MEMBER_SLUGS: readonly string[] = PHONE_SETTINGS_SLUGS.filter(
  (s) => !PHONE_ADMIN_SLUGS.includes(s) && !PHONE_DEVELOPER_SLUGS.includes(s) && s !== "paperless" && s !== "knowledge-graph",
);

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
