// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1016 — the 390 px sweep. As an admin on a phone-sized screen, every Settings page
// (plus each Household view) and the main routes: the right page loads (URL and h1), the
// page is not wider than the screen, axe finds nothing (and every page has an h1), and
// Settings pages show none of the glossary's banned words.
//
// Needs a signed-in ADMIN smoke account (LUMOGIS_E2E_EXPECT_ADMIN=1): the admin pages are
// the bulk of the sweep. The data routes are served from long-name route mocks
// (phoneFixtures.ts), so no list is empty and the entry and document pages are never
// skipped. Mocking is fine here: the spec asserts client layout, not server logic.
// The glossary import is relative: the `@/` alias is not resolved in tests/e2e.

import { expect, test } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { mockPhoneData } from "./phoneFixtures";
import {
  PHONE_ADMIN_SLUGS,
  PHONE_DEVELOPER_SLUGS,
  PHONE_DOCUMENT_ID,
  PHONE_ENTRY_ID,
  PHONE_ROUTES,
  PHONE_SCOPED_SLUGS,
  PHONE_SETTINGS_SLUGS,
  PHONE_SETTINGS_TITLES,
} from "./phonePages";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
// LUM-1048: the sweep helpers moved to sweep.ts so the 1440 and member sweeps reuse them.
import { sweep, type Visit } from "./sweep";

const EXPECT_ADMIN = process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1";

test.describe("phone layout (390 px), signed in as an admin", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!EXPECT_ADMIN, "Needs an admin smoke account: set LUMOGIS_E2E_EXPECT_ADMIN=1.");
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test.setTimeout(240_000);

  test.beforeEach(async ({ page }) => {
    await mockPhoneData(page);
    await loginWithSmokeCredentials(page);
  });

  // Developer pages may use technical words. The Health page lists the stack's services by
  // the names the server gives them ("Orchestrator", "Ollama"): server data, not client copy
  // (the source-level vocabulary test covers the page's own strings).
  // Knowledge graph is an everyone page (LUM-1061), but an admin gets the admin view (the
  // switch, "FalkorDB"), so this admin sweep checks it against the admin words.
  const wordsFor = (slug: string): Visit["words"] | undefined =>
    PHONE_DEVELOPER_SLUGS.includes(slug) || slug === "health"
      ? undefined
      : PHONE_ADMIN_SLUGS.includes(slug) || slug === "knowledge-graph"
        ? "admin"
        : "member";

  test("Settings pages: you, email, connections", async ({ page }) => {
    const slugs = PHONE_SETTINGS_SLUGS.filter((s) => !PHONE_ADMIN_SLUGS.includes(s) && !PHONE_DEVELOPER_SLUGS.includes(s));
    await sweep(page, slugs.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s], words: wordsFor(s) })));
  });

  test("Settings pages: household and advanced (admin)", async ({ page }) => {
    await sweep(page, PHONE_ADMIN_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s], words: wordsFor(s) })));
  });

  test("Settings pages: developer tools (overflow and axe only)", async ({ page }) => {
    // Developer pages may use technical words; they still must fit a phone.
    await sweep(page, PHONE_DEVELOPER_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s] })));
  });

  test("Household views of the scoped pages", async ({ page }) => {
    await sweep(
      page,
      PHONE_SCOPED_SLUGS.map((s) => ({ url: `/settings/${s}?view=household`, title: PHONE_SETTINGS_TITLES[s], words: "admin" as const })),
    );
  });

  test("main routes (long names from route mocks)", async ({ page }) => {
    // Data routes: overflow and axe only. Their text is the household's own data, so a
    // word check there would fail on content; the source-level vocabulary test covers
    // the pages' own strings.
    const withData = new Set(["/approvals", "/entities", "/documents", "/capture"]);
    // Capture opens on Compose; the mocked captures are listed under Inbox.
    const tabs: Record<string, string> = { "/capture": "Inbox" };
    // LUM-1048: /search shows results (typed query, mocked /api/v1/memory/search).
    await sweep(
      page,
      PHONE_ROUTES.map((url) => ({ url, data: withData.has(url), tab: tabs[url], search: url === "/search" ? "phone" : undefined })),
    );
  });

  test("an entry page, a document page and a document chat (the two PageHeader changes)", async ({ page }) => {
    await sweep(page, [
      { url: `/entities/${PHONE_ENTRY_ID}`, data: true },
      { url: `/documents/${PHONE_DOCUMENT_ID}`, data: true },
      { url: `/documents/${PHONE_DOCUMENT_ID}/chat`, data: true },
    ]);
  });

  test("overflow check can fail, and its premise holds at 390 px", async ({ page }) => {
    await page.goto("/settings/profile");
    await expect(page.locator("#lumogis-main h1").first()).toBeVisible({ timeout: 20_000 });
    const overflow = await page.evaluate(() => ({
      main: getComputedStyle(document.getElementById("lumogis-main")!).overflowX,
      shell: getComputedStyle(document.querySelector(".lumogis-shell")!).overflowX,
    }));
    expect(overflow).toEqual({ main: "auto", shell: "clip" });
    await expectNoPageHorizontalOverflow(page);
    await page.evaluate(() => {
      const wide = document.createElement("div");
      wide.style.cssText = "width:2000px;height:4px";
      document.getElementById("lumogis-main")!.appendChild(wide);
    });
    await expect(expectNoPageHorizontalOverflow(page)).rejects.toThrow();
  });
});

// LUM-1047: a narrow desktop window (600 px, no touch): `max-width: 719px` matches, `pointer: coarse`
// does not, so the 16 px rule must still apply. The shell checks need no touch either, but the
// window is not a phone, so only the 16 px and sideways-overflow checks run here.
test.describe("narrow desktop window (600 px, no touch)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!EXPECT_ADMIN, "Needs an admin smoke account: set LUMOGIS_E2E_EXPECT_ADMIN=1.");
  test.use({ viewport: { width: 600, height: 900 }, hasTouch: false });
  test.setTimeout(240_000);

  test.beforeEach(async ({ page }) => {
    await mockPhoneData(page);
    await loginWithSmokeCredentials(page);
  });

  test("text boxes are 16 px and nothing overflows sideways", async ({ page }) => {
    const urls = ["/chat", "/documents", "/capture", "/settings/profile", "/settings/health"];
    await sweep(page, urls.map((url) => ({ url })), false);
  });
});
