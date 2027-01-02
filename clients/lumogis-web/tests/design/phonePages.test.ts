// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1016 — the 390 px sweep's page list (tests/e2e/phonePages.ts) must equal the
// SETTINGS list, so a new Settings page cannot skip the sweep.

import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import {
  PHONE_ADMIN_SLUGS,
  PHONE_DEVELOPER_SLUGS,
  PHONE_MEMBER_SLUGS,
  PHONE_ROUTES,
  PHONE_SCOPED_SLUGS,
  PHONE_SETTINGS_SLUGS,
  PHONE_SETTINGS_TITLES,
} from "../e2e/phonePages";
import { SRC_DIR, stripComments } from "../helpers/sourceFiles";
import { listedGroups } from "../../src/features/settings/settingsNav";

interface NavEntry {
  slug: string;
  title: string;
  audience: string;
  scoped: boolean;
}

function navEntries(): NavEntry[] {
  const src = stripComments(readFileSync(path.join(SRC_DIR, "features/settings/settingsNav.ts"), "utf8"));
  const out: NavEntry[] = [];
  for (const line of src.split("\n")) {
    const m = line.match(/\{ group: "\w+", slug: "([\w-]+)", title: "((?:[^"\\]|\\.)*)".*?audience: "(\w+)"/);
    if (m) out.push({ slug: m[1]!, title: m[2]!.replace(/\\'/g, "'"), audience: m[3]!, scoped: /scope: \{/.test(line) });
  }
  return out;
}

describe("the phone sweep covers every Settings page", () => {
  const entries = navEntries();

  it("reads the real SETTINGS list (so the checks below are not vacuous)", () => {
    expect(entries.length).toBeGreaterThanOrEqual(25);
  });
  it("PHONE_SETTINGS_SLUGS equals the set of all SETTINGS slugs, developer pages included", () => {
    expect([...PHONE_SETTINGS_SLUGS].sort()).toEqual(entries.map((e) => e.slug).sort());
  });
  it("PHONE_SCOPED_SLUGS equals the slugs whose entry has a scope", () => {
    expect([...PHONE_SCOPED_SLUGS].sort()).toEqual(entries.filter((e) => e.scoped).map((e) => e.slug).sort());
  });
  it("the developer and admin lists equal the entries' audience", () => {
    expect([...PHONE_DEVELOPER_SLUGS].sort()).toEqual(entries.filter((e) => e.audience === "developer").map((e) => e.slug).sort());
    expect([...PHONE_ADMIN_SLUGS].sort()).toEqual(entries.filter((e) => e.audience === "admin").map((e) => e.slug).sort());
  });
  it("every slug's title is the one SETTINGS has (the sweep asserts the h1 against it)", () => {
    for (const e of entries) expect(PHONE_SETTINGS_TITLES[e.slug], e.slug).toBe(e.title);
  });
  it("PHONE_ROUTES includes the main pages", () => {
    for (const r of ["/approvals", "/entities", "/documents", "/search", "/email", "/capture", "/settings"]) {
      expect(PHONE_ROUTES).toContain(r);
    }
  });

  it("LUM-1048: PHONE_MEMBER_SLUGS equals what a member with nothing set up is listed", () => {
    const listed = listedGroups({
      isAdmin: false,
      devTools: false,
      shell: {
        state: "ready",
        flags: {
          email_connected: false, can_act: false, pending_approvals: 0, voice_available: false,
          online_ai_allowed: false, knowledge_graph_on: false, web_search_available: false, calendar_on: false, feeds_on: false, paperless_on: false,
          mailbox_count: 0, account_label: null,
        },
      },
    }).flatMap((g) => g.entries.map((e) => e.slug));
    expect([...PHONE_MEMBER_SLUGS].sort()).toEqual(listed.sort());
  });
});
