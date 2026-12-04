// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Lumogis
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

import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

import { bannedWords } from "../../src/copy/glossary";
import { expectNoPageHorizontalOverflow, pageOverflowPx } from "./layout";
import { LONG_TOKEN, mockPhoneData } from "./phoneFixtures";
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

const EXPECT_ADMIN = process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1";

interface Visit {
  url: string;
  /** The h1 the page must show, when known (Settings pages). */
  title?: string;
  /** Check the rendered text for the glossary's banned words. */
  words?: "member" | "admin";
  /** Wait for the mocked long name to render before measuring (the h1 shows before the data). */
  data?: boolean;
  /** Open this tab first: the data is not on the page's first tab (Capture opens on Compose). */
  tab?: string;
}

/**
 * LUM-1047: iOS Safari zooms the page when a text box under 16 px takes focus. Every visible
 * text box, text area and select on the page must compute to at least 16 px (the unlayered rule
 * at the end of ui.css), on a touch screen and in a narrow desktop window alike.
 */
async function smallTextBoxes(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const skip = new Set(["checkbox", "radio", "range", "file", "color", "button", "submit", "reset", "hidden"]);
    const out: string[] = [];
    for (const el of Array.from(document.querySelectorAll<HTMLElement>("input, textarea, select"))) {
      if (el instanceof HTMLInputElement && skip.has(el.type)) continue;
      const box = el.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      const size = parseFloat(getComputedStyle(el).fontSize);
      if (size < 16) {
        const name = el.getAttribute("aria-label") ?? el.id ?? el.tagName.toLowerCase();
        out.push(`text box "${name}" computes ${size}px (iOS zooms the page under 16px)`);
      }
    }
    return out;
  });
}

/**
 * LUM-1047: the shell is fixed and fills the screen, and `#lumogis-main` (not the document)
 * does the scrolling without moving the shell. The two document-level checks of LUM-1016 could
 * not fail with a fixed shell, so they are replaced by these.
 */
async function shellProblems(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const out: string[] = [];
    const shell = document.querySelector<HTMLElement>(".lumogis-shell");
    if (shell === null) return ["there is no .lumogis-shell"];
    if (getComputedStyle(shell).position !== "fixed") out.push("the shell is not position: fixed");
    const r = shell.getBoundingClientRect();
    if (Math.abs(r.top) > 1) out.push(`the shell starts ${r.top}px down the screen`);
    if (Math.abs(r.height - innerHeight) > 1) out.push(`the shell is ${r.height}px tall on a ${innerHeight}px screen`);
    const main = document.getElementById("lumogis-main");
    if (main !== null) {
      if (main.scrollWidth > main.clientWidth + 1) out.push("#lumogis-main scrolls sideways");
      if (main.scrollHeight > main.clientHeight + 1) {
        main.scrollTop = 200;
        if (main.scrollTop <= 0) out.push("#lumogis-main does not scroll");
        if (Math.abs(shell.getBoundingClientRect().top - r.top) > 1) out.push("scrolling #lumogis-main moved the shell");
        main.scrollTop = 0;
      }
    }
    return out;
  });
}

async function visit(page: Page, v: Visit, touch = true): Promise<string[]> {
  const problems: string[] = [];
  const at = (msg: string): void => void problems.push(`${v.url}: ${msg}`);
  await page.goto(v.url);
  const h1 = page.locator("#lumogis-main h1").first();
  try {
    await expect(h1).toBeVisible({ timeout: 20_000 });
  } catch {
    at("no h1 became visible (blank page, 404 or redirect)");
    return problems;
  }
  if (v.tab !== undefined) await page.getByRole("tab", { name: v.tab, exact: true }).click();
  if (v.data) {
    try {
      await expect(page.locator("#lumogis-main").getByText(LONG_TOKEN).first()).toBeVisible({ timeout: 20_000 });
    } catch {
      at("the long-name data did not render, so the layout was not tested");
      return problems;
    }
  }
  const want = new URL(v.url, "http://x");
  const got = new URL(page.url());
  if (!got.pathname.startsWith(want.pathname)) at(`landed on ${got.pathname} instead`);
  if (v.title !== undefined) {
    const text = (await h1.innerText()).trim();
    if (text !== v.title) at(`h1 is "${text}", expected "${v.title}"`);
  }
  const over = await pageOverflowPx(page);
  if (over > 1) at(`the page is ${over}px wider than the screen`);
  for (const line of await smallTextBoxes(page)) at(line);
  if (touch) for (const line of await shellProblems(page)) at(line);

  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  for (const x of axe.violations) at(`axe ${x.id} (${x.impact}): ${x.nodes.length} node(s)`);
  const heading = await new AxeBuilder({ page }).withRules(["page-has-heading-one"]).analyze();
  for (const x of heading.violations) at(`axe ${x.id}: the page has no h1`);

  if (v.words) {
    const text = await page.locator("#lumogis-main").innerText();
    for (const w of bannedWords()) {
      if (w.audience === "members" && v.words === "admin") continue;
      const m = text.match(w.re);
      if (m) at(`says "${m[0]}" (say ${w.say})`);
    }
  }
  return problems;
}

async function sweep(page: Page, visits: Visit[], touch = true): Promise<void> {
  const problems: string[] = [];
  for (const v of visits) problems.push(...(await visit(page, v, touch)));
  expect(problems, problems.join("\n")).toEqual([]);
}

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
  const wordsFor = (slug: string): Visit["words"] | undefined =>
    PHONE_DEVELOPER_SLUGS.includes(slug) || slug === "health" ? undefined : PHONE_ADMIN_SLUGS.includes(slug) ? "admin" : "member";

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
    await sweep(page, PHONE_ROUTES.map((url) => ({ url, data: withData.has(url), tab: tabs[url] })));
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
