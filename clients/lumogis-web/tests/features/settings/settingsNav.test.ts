// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The one list of Settings pages (LUM-993 Pass 3, regrouped by LUM-1061): every
// old address has exactly one new home, slugs are unique, every page has help
// text, members never see household or developer pages, and an optional part is
// listed only once set up, or as its "Add …" row.

import { describe, expect, it } from "vitest";

import type { MeShellState, ShellQuery } from "../../../src/api/meShell";
import { help } from "../../../src/copy/help";
import { AdminStopPhrasesView } from "../../../src/features/admin/AdminStopPhrasesView";
import { MeWontLearnView } from "../../../src/features/me/MeWontLearnView";
import { mergeQuery } from "../../../src/features/settings/legacyQuery";
import {
  GROUPS,
  SETTINGS,
  isListed,
  legacyRedirectMap,
  listedGroups,
  mayOpen,
  oldAddressPaths,
  rowTitle,
  type Viewer,
} from "../../../src/features/settings/settingsNav";

// The 34 old addresses LUM-993 named: 16 /me/*, 15 /admin/*, /audit, /me, /admin;
// /admin/integrity (LUM-970); and the seven Settings slugs LUM-1061 retired.
const OLD_ME = [
  "profile", "appearance", "notifications", "email-signals", "email-labels", "relevance", "sources", "connectors",
  "llm-providers", "mcp-tokens", "permissions", "privacy-mode", "shared-items", "wont-learn", "export", "tools-capabilities",
].map((s) => `/me/${s}`);
const OLD_ADMIN = [
  "users", "connector-credentials", "system-mail", "connector-permissions", "mcp-tokens", "shared-items", "audit",
  "diagnostics", "system-status", "privacy-mode", "search-settings", "knowledge-graph", "secure-address",
  "feature-flags", "safety", "integrity",
].map((s) => `/admin/${s}`);
const REMOVED_SLUGS: Record<string, string> = {
  "ai-services": "/settings/models",
  "search-ranking": "/settings/models",
  "data-check": "/settings/health#data-check",
  "email-labels": "/settings/email#labels",
  "what-matters": "/settings/email#what-matters",
  sources: "/settings/feeds",
};

function flags(over: Partial<MeShellState> = {}): MeShellState {
  return {
    email_connected: false,
    can_act: false,
    pending_approvals: 0,
    voice_available: false,
    online_ai_allowed: false,
    knowledge_graph_on: false,
    web_search_available: false,
    calendar_on: false,
    feeds_on: false,
    paperless_on: false,
    mailbox_count: 0,
    account_label: null,
    ...over,
  };
}
const ready = (over: Partial<MeShellState> = {}): ShellQuery => ({ state: "ready", flags: flags(over) });
const ALL_ON = { email_connected: true, calendar_on: true, feeds_on: true, paperless_on: true, knowledge_graph_on: true, speaker_linked: true, connected_apps_on: true };

function rows(viewer: Viewer): string[] {
  return listedGroups(viewer).flatMap((g) => g.entries.map((e) => rowTitle(e, viewer)));
}

describe("settingsNav", () => {
  it("groups in order: You, AI models, Privacy and data, Apps, Household, For developers", () => {
    expect(GROUPS.map((g) => g.title)).toEqual(["You", "AI models", "Privacy and data", "Apps", "Household", "For developers"]);
    const admin: Viewer = { isAdmin: true, devTools: true, shell: ready(ALL_ON) };
    for (const g of GROUPS) {
      expect(SETTINGS.some((e) => e.group === g.id && isListed(e, admin)), g.id).toBe(true);
    }
  });

  it.each([
    ["admin, all flags false", { isAdmin: true, devTools: false, shell: ready() }, 28],
    ["admin, all flags true", { isAdmin: true, devTools: false, shell: ready(ALL_ON) }, 32],
    ["member, all flags false", { isAdmin: false, devTools: false, shell: ready() }, 19],
    ["member, email + KG on", { isAdmin: false, devTools: false, shell: ready({ email_connected: true, knowledge_graph_on: true }) }, 20],
  ] as const)("lists the right rows for %s (%i)", (_name, viewer, count) => {
    expect(rows(viewer)).toHaveLength(count);
  });

  it("admin with every flag off: Add rows for Email, Calendar and Feeds, no Paperless, no Knowledge graph", () => {
    const apps = listedGroups({ isAdmin: true, devTools: false, shell: ready() }).find((g) => g.group.id === "apps")!;
    const v: Viewer = { isAdmin: true, devTools: false, shell: ready() };
    expect(apps.entries.map((e) => rowTitle(e, v))).toEqual([
      "Apps",
      "Email · Add your mailbox",
      "Calendar · Add",
      "Feeds and web pages · Add",
      "Connected services",
      "Web search",
      "Home Assistant",
      "Text cleaner",
    ]);
  });

  it("admin with every flag on: the parts by name, no Add titles", () => {
    const v: Viewer = { isAdmin: true, devTools: false, shell: ready(ALL_ON) };
    const apps = listedGroups(v).find((g) => g.group.id === "apps")!;
    expect(apps.entries.map((e) => rowTitle(e, v))).toEqual([
      "Apps",
      "Email",
      "Calendar",
      "Feeds and web pages",
      "Paperless",
      "Connected services",
      "Connected AI apps",
      "Knowledge graph",
      "Web search",
      "Home Assistant",
      "Text cleaner",
    ]);
  });

  it("member with email and the graph on: Email and Knowledge graph rows, Feeds as Add, no Apps", () => {
    const v: Viewer = { isAdmin: false, devTools: false, shell: ready({ email_connected: true, knowledge_graph_on: true }) };
    const apps = listedGroups(v).find((g) => g.group.id === "apps")!;
    expect(apps.entries.map((e) => rowTitle(e, v))).toEqual([
      "Email",
      "Calendar · Add",
      "Feeds and web pages · Add",
      "Connected services",
      "Knowledge graph",
    ]);
  });

  it("hides every optional row while me/shell loads, and lists every other row", () => {
    for (const shell of [undefined, { state: "loading" } as const]) {
      const v: Viewer = { isAdmin: true, devTools: false, shell };
      const listed = SETTINGS.filter((e) => isListed(e, v));
      expect(listed.some((e) => e.requires)).toBe(false);
      expect(listed).toHaveLength(SETTINGS.filter((e) => e.audience !== "developer" && !e.requires).length);
    }
  });

  it("when me/shell failed, lists rows with an Add form under their plain title, and hides the rest", () => {
    const v: Viewer = { isAdmin: true, devTools: false, shell: { state: "error" } };
    const titles = rows(v);
    expect(titles).toContain("Email");
    expect(titles).toContain("Feeds and web pages");
    expect(titles).toContain("Calendar");
    expect(titles).not.toContain("Paperless");
    expect(titles).not.toContain("Knowledge graph");
    expect(titles.some((t) => t.includes("· Add"))).toBe(false);
  });

  it("LUM-1192: lists Connected AI apps only when the server says AI apps can connect", () => {
    const entry = SETTINGS.find((e) => e.slug === "connected-apps")!;
    const who = (shell?: ShellQuery): Viewer => ({ isAdmin: true, devTools: false, shell });
    expect(isListed(entry, who(ready({ connected_apps_on: true })))).toBe(true);
    for (const shell of [ready({ connected_apps_on: false }), ready(), { state: "loading" } as const, { state: "error" } as const, undefined]) {
      expect(isListed(entry, who(shell)), JSON.stringify(shell)).toBe(false);
    }
    // Still opens from its address, so earlier keys can be removed there.
    expect(mayOpen(entry, { isAdmin: false })).toBe(true);
  });

  it("sends every removed slug to its new page and section", () => {
    const map = legacyRedirectMap();
    for (const [slug, to] of Object.entries(REMOVED_SLUGS)) {
      expect(map[`/settings/${slug}`], slug).toBe(to);
      expect(SETTINGS.some((e) => e.slug === slug), slug).toBe(false);
    }
  });

  it("covers exactly the old addresses, each with one target page", () => {
    const map = legacyRedirectMap();
    const removed = Object.keys(REMOVED_SLUGS).map((s) => `/settings/${s}`);
    expect(Object.keys(map).sort()).toEqual([...OLD_ME, ...OLD_ADMIN, ...removed, "/audit", "/me", "/admin"].sort());
    const slugs = new Set(SETTINGS.map((e) => e.slug));
    for (const to of Object.values(map)) {
      const slug = to.replace(/^\/settings\//, "").split(/[?#]/)[0]!;
      expect(slugs.has(slug), to).toBe(true);
    }
    const all = SETTINGS.flatMap((e) => oldAddressPaths(e));
    expect(new Set(all).size).toBe(all.length);
  });

  it("lands old addresses on their sections, and the AI models page needs no household view", () => {
    const map = legacyRedirectMap();
    expect(map["/me/email-labels"]).toBe("/settings/email#labels");
    expect(map["/me/relevance"]).toBe("/settings/email#what-matters");
    expect(map["/admin/integrity"]).toBe("/settings/health#data-check");
    expect(map["/admin/privacy-mode"]).toBe("/settings/privacy");
    expect(map["/me/privacy-mode"]).toBe("/settings/privacy");
    // LUM-1092: /settings/privacy is a page of its own now, not a removed slug.
    expect(map["/settings/privacy"]).toBeUndefined();
    expect(map["/admin/search-settings"]).toBe("/settings/models");
    expect(map["/me/sources"]).toBe("/settings/feeds");
  });

  it("sends old household addresses of Mine/Household pages to the Household view", () => {
    const map = legacyRedirectMap();
    expect(map["/admin/mcp-tokens"]).toBe("/settings/connected-apps?view=household");
    expect(map["/me/mcp-tokens"]).toBe("/settings/connected-apps");
    expect(map["/admin/audit"]).toBe("/settings/activity?view=household");
    expect(map["/audit"]).toBe("/settings/activity");
    expect(map["/admin/users"]).toBe("/settings/members");
    expect(map["/me"]).toBe("/settings/profile");
    expect(map["/admin"]).toBe("/settings/members");
  });

  it("keeps the old query string, with the target's own keys winning, and the target's section last", () => {
    expect(mergeQuery("/settings/connected-apps", "?x=1")).toBe("/settings/connected-apps?x=1");
    expect(mergeQuery("/settings/activity?view=household", "?offset=40&x=1")).toBe("/settings/activity?offset=40&x=1&view=household");
    expect(mergeQuery("/settings/activity?view=household", "?view=mine")).toBe("/settings/activity?view=household");
    expect(mergeQuery("/settings/profile", "")).toBe("/settings/profile");
    expect(mergeQuery("/settings/email#labels", "?x=1")).toBe("/settings/email?x=1#labels");
    expect(mergeQuery("/settings/email#labels", "")).toBe("/settings/email#labels");
  });

  it("LUM-1018: lists How Lumogis answers you under You for a member and an admin, after Profile", () => {
    const entry = SETTINGS.find((e) => e.slug === "instructions")!;
    expect(entry).toMatchObject({ group: "you", title: "How Lumogis answers you", audience: "everyone", helpKey: "instructions" });
    for (const who of [{ isAdmin: false, devTools: false }, { isAdmin: true, devTools: false }]) {
      expect(isListed(entry, who)).toBe(true);
      const you = listedGroups(who).find((g) => g.group.id === "you")!;
      const slugs = you.entries.map((e) => e.slug);
      expect(slugs.indexOf("instructions")).toBe(slugs.indexOf("profile") + 1);
    }
  });

  it("has unique slugs, a known group, and help text for every page", () => {
    const slugs = SETTINGS.map((e) => e.slug);
    expect(new Set(slugs).size).toBe(slugs.length);
    const groups = new Set(GROUPS.map((g) => g.id));
    for (const e of SETTINGS) {
      expect(groups.has(e.group), e.slug).toBe(true);
      const copy = help[e.helpKey] as { page?: string; about?: string };
      expect(copy.page, `${e.slug}: help.${e.helpKey}.page`).toBeTruthy();
      expect(copy.about, `${e.slug}: help.${e.helpKey}.about`).toBeTruthy();
      // Exactly one of a single view or Mine/Household views.
      expect(("Component" in e && e.Component !== undefined) !== (e.scope !== undefined), e.slug).toBe(true);
      // An Add label only on a page that has a requirement.
      if (e.addLabel) expect(e.requires, e.slug).toBeTruthy();
    }
  });

  it("shows members no household or developer pages, and admins developer pages only with the switch", () => {
    const member: Viewer = { isAdmin: false, devTools: true, shell: ready() };
    const admin: Viewer = { isAdmin: true, devTools: false, shell: ready() };
    const adminDev: Viewer = { isAdmin: true, devTools: true, shell: ready() };
    expect(SETTINGS.filter((e) => isListed(e, member)).every((e) => e.audience === "everyone")).toBe(true);
    expect(listedGroups(member).map((g) => g.group.id)).toEqual(["you", "models", "data", "apps"]);
    expect(listedGroups(admin).map((g) => g.group.id)).toEqual(["you", "models", "data", "apps", "household"]);
    expect(listedGroups(adminDev).map((g) => g.group.id)).toContain("developers");
    // Opening by address: members are kept out; developer pages open for admins even with the switch off.
    const dev = SETTINGS.find((e) => e.slug === "diagnostics")!;
    expect(mayOpen(dev, member)).toBe(false);
    expect(mayOpen(dev, admin)).toBe(true);
    expect(mayOpen(SETTINGS.find((e) => e.slug === "members")!, member)).toBe(false);
    expect(mayOpen(SETTINGS.find((e) => e.slug === "apps")!, member)).toBe(false);
    expect(mayOpen(SETTINGS.find((e) => e.slug === "connected-apps")!, member)).toBe(true);
    // A page whose part is not set up still opens from its address (it is where you set it up).
    expect(mayOpen(SETTINGS.find((e) => e.slug === "knowledge-graph")!, member)).toBe(true);
  });

  it("LUM-960: Names Lumogis won't learn has a Mine list and a Household list", () => {
    const entry = SETTINGS.find((e) => e.slug === "wont-learn")!;
    expect(entry.scope?.mine).toBe(MeWontLearnView);
    expect(entry.scope?.household).toBe(AdminStopPhrasesView);
  });

  it("LUM-1092: Privacy is the first row of Privacy and data for an admin and a member", () => {
    for (const isAdmin of [true, false]) {
      const group = listedGroups({ isAdmin, devTools: false, shell: ready() }).find((g) => g.group.id === "data");
      expect(group?.entries[0]?.slug).toBe("privacy");
      expect(group?.entries[0]?.title).toBe("Privacy");
    }
    expect(SETTINGS.find((e) => e.slug === "privacy")?.audience).toBe("everyone");
  });

  it("LUM-1038: What went online is a Privacy and data page with a Mine and a Household view", () => {
    const entry = SETTINGS.find((e) => e.slug === "online")!;
    expect(entry.group).toBe("data");
    expect(entry.title).toBe("What went online");
    expect(entry.audience).toBe("everyone");
    expect(entry.scope).toBeDefined();
  });
});

describe("Home Assistant page (LUM-908)", () => {
  const entry = SETTINGS.find((e) => e.slug === "home-assistant")!;

  it("is an admin-only Apps page that needs no shell flag, so an admin can set it up from nothing", () => {
    expect(entry.group).toBe("apps");
    expect(entry.title).toBe("Home Assistant");
    expect(entry.audience).toBe("admin");
    expect(entry.helpKey).toBe("homeAssistant");
    expect(entry.requires).toBeUndefined();
    expect(isListed(entry, { isAdmin: true, devTools: false, shell: ready() })).toBe(true);
  });

  it("a member is not shown it", () => {
    expect(isListed(entry, { isAdmin: false, devTools: false, shell: ready() })).toBe(false);
  });
});

describe("Web search page (LUM-56)", () => {
  const entry = SETTINGS.find((e) => e.slug === "web-search")!;

  it("is an admin-only Apps page that needs no shell flag, so an admin finds it while web search is off", () => {
    expect(entry.group).toBe("apps");
    expect(entry.title).toBe("Web search");
    expect(entry.audience).toBe("admin");
    expect(entry.helpKey).toBe("webSearch");
    expect(entry.requires).toBeUndefined();
    expect(isListed(entry, { isAdmin: true, devTools: false, shell: ready() })).toBe(true);
  });

  it("a member is neither shown it nor allowed to open it", () => {
    const member: Viewer = { isAdmin: false, devTools: false, shell: ready() };
    expect(isListed(entry, member)).toBe(false);
    expect(mayOpen(entry, member)).toBe(false);
  });
});

describe("Text cleaner page (LUM-1124)", () => {
  const entry = SETTINGS.find((e) => e.slug === "text-cleaner")!;
  const admin = (shell: ShellQuery): Viewer => ({ isAdmin: true, devTools: false, shell });

  it("is listed for an admin, whatever the shell says", () => {
    expect(isListed(entry, admin(ready()))).toBe(true);
    expect(isListed(entry, admin({ state: "loading" }))).toBe(true);
    expect(isListed(entry, admin({ state: "error" }))).toBe(true);
  });

  it("a member is neither shown it nor allowed to open it, whatever the shell says", () => {
    const member: Viewer = { isAdmin: false, devTools: false, shell: ready() };
    expect(isListed(entry, member)).toBe(false);
    expect(mayOpen(entry, member)).toBe(false);
  });
});
