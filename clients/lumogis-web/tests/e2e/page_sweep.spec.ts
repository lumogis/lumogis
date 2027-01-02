// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1048 (item 9, and Later 2) — the page sweep at 1440 px (admin) and as a member at
// 390 px and 1440 px, with /search showing (mocked) results, plus the Settings index values,
// the Look and feel preview cards and the Settings subpage header on a phone.
//
// The written checklist (also in the LUM-1048 plan):
//  1. One spacing scale: gaps and padding from Tailwind's 4 px scale; no arbitrary px in page
//     bodies except documented touch sizes (44px).
//  2. One type scale: page titles PageHeader (text-2xl); section titles text-base/text-lg;
//     body text-sm; captions text-xs; no other sizes in page bodies.
//  3. One button style per role: main default; secondary outline/ghost; destructive
//     destructive or ghost + text-destructive; icon-only buttons have an accessible name.
//  4. Touch targets: at 390 px with a coarse pointer, every button, tab, menu item and row
//     link is at least 44 × 44 px.
//  5. No cut-off key text: an h1, a Settings row title or a button label is never truncated;
//     long user data may truncate with the full text in `title` or the accessible name.
//  6. No sideways scroll, and no text box under 16 px.
//
// ASSERTED: overflow, the 16 px rule, axe, an h1, and touch targets on the surfaces LUM-1048
// builds (sweep.ts TOUCH_TARGET_ASSERTED, which since LUM-1081 holds the Library rows and its
// All / Shared with the household switch). REPORTED (test annotations, not failures): touch
// targets and the type scale everywhere else — the ratchet note is in sweep.ts.
//
// LUM-1081: the sweep also runs with the Dark theme chosen (admin at 1440, member at 390
// touch). Everything is asserted except axe `color-contrast`, which is reported until
// `DARK_CONTRAST_ASSERTED` (sweep.ts) is flipped. Two more tests read the focus ring and the
// layer backdrop as drawn, in both themes.
//
// Vacuous-test principle: client layout only; data routes and the Settings inputs are
// mocked. The member sweep MUST run in CI (web-e2e.yml sets DEMO_MEMBER_*): its skip is not
// on the skip allowlist. Locally without member creds it skips and is not evidence.

import { expect, test, type Page } from "@playwright/test";

import { mockPhoneData } from "./phoneFixtures";
import { PHONE_DOCUMENT_ID, PHONE_MEMBER_SLUGS, PHONE_ROUTES, PHONE_SETTINGS_SLUGS, PHONE_SETTINGS_TITLES } from "./phonePages";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import {
  sweep,
  TOUCH_TARGET_ASSERTED,
  TOUCH_TARGET_REPORTED,
  touchTargetProblems,
  typeScaleReport,
  visit,
  type Visit,
} from "./sweep";
import { hasTwoUserCreds, loginAs, memberCreds, twoUserCredsSkipMessage } from "./two-user-auth";

const EXPECT_ADMIN = process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1";
const withData = new Set(["/approvals", "/entities", "/documents", "/capture"]);
const partsOf: Record<string, readonly string[]> = { "/today": ["Appointments", "Reminders", "Email", "House", "New this week"] };
const mainRoutes = (routes: readonly string[]): Visit[] =>
  routes.map((url) => ({
    url,
    data: withData.has(url),
    parts: partsOf[url],
    search: url === "/search" ? "phone" : undefined,
  }));

/** LUM-1081: choose the Dark theme the way a member does (the stored key `initTheme()` reads). */
async function chooseDark(page: Page): Promise<void> {
  await page.addInitScript(() => localStorage.setItem("lumogis-theme", "dark"));
}

const settingsVisits = (): Visit[] =>
  PHONE_SETTINGS_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s] }));

async function report(page: Page, urls: string[]): Promise<void> {
  const lines: string[] = [];
  for (const url of urls) {
    await page.goto(url);
    await expect(page.locator("#lumogis-main h1").first()).toBeVisible({ timeout: 20_000 });
    for (const l of await touchTargetProblems(page, TOUCH_TARGET_REPORTED)) lines.push(`${url}: ${l}`);
    for (const l of await typeScaleReport(page)) lines.push(`${url}: ${l}`);
  }
  test.info().annotations.push({ type: "reported (not asserted)", description: lines.join("\n") || "none" });
}

test.describe("page sweep, admin at 1440 × 900", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!EXPECT_ADMIN, "Needs an admin smoke account: set LUMOGIS_E2E_EXPECT_ADMIN=1.");
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(300_000);

  test.beforeEach(async ({ page }) => {
    await mockPhoneData(page);
    await loginWithSmokeCredentials(page);
  });

  test("main routes, /search with results", async ({ page }) => {
    await sweep(page, mainRoutes(PHONE_ROUTES), false);
  });

  test("every Settings page and the Household views", async ({ page }) => {
    await sweep(
      page,
      PHONE_SETTINGS_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s] })),
      false,
    );
  });

  test("reported: touch targets and the type scale (not asserted)", async ({ page }) => {
    await report(page, ["/chat", "/search", "/documents", "/settings"]);
  });

  test("type-scale report on /settings (LUM-1082)", async ({ page }) => {
    await page.goto("/settings");
    await expect(page.locator("#lumogis-main h1").first()).toBeVisible({ timeout: 20_000 });
    // A clean page reports nothing: body text is 15 px (the root), every other size is a step.
    expect(await typeScaleReport(page)).toEqual([]);
    // The report is not vacuous: a size off the scale is named.
    await page.evaluate(() => {
      const p = document.createElement("p");
      p.style.fontSize = "17px";
      p.textContent = "off scale";
      document.getElementById("lumogis-main")!.appendChild(p);
    });
    const lines = await typeScaleReport(page);
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain("17px");
  });
});

test.describe("page sweep, member", () => {
  test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);
  test.setTimeout(300_000);

  for (const vp of [
    { name: "390 (touch)", viewport: { width: 390, height: 844 }, hasTouch: true },
    { name: "1440", viewport: { width: 1440, height: 900 }, hasTouch: false },
  ]) {
    test.describe(vp.name, () => {
      test.use({ viewport: vp.viewport, hasTouch: vp.hasTouch });

      test.beforeEach(async ({ page }) => {
        await mockPhoneData(page);
        await loginAs(page, memberCreds.email, memberCreds.password);
      });

      test("main pages, /search with results, and every Settings page a member sees", async ({ page }) => {
        await sweep(
          page,
          [
            ...mainRoutes(["/chat", "/search", "/documents", "/capture", "/settings"]),
            ...PHONE_MEMBER_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s] })),
          ],
          vp.hasTouch,
        );
        await page.goto("/settings");
        const home = page.getByTestId("settings-home");
        await expect(home).toBeVisible();
        await expect(home.getByRole("link", { name: /^Apps/ })).toHaveCount(0);
        await expect(home.getByRole("link", { name: /^Members and invites/ })).toHaveCount(0);
      });
    });
  }
});

/** me/shell and the models list as the Settings index reads them (mocked). */
async function mockSettingsInputs(page: Page, shell: Record<string, unknown>): Promise<void> {
  await page.route("**/api/v1/me/shell", async (route) => {
    const res = await route.fetch().catch(() => null);
    const real = res && res.ok() ? ((await res.json().catch(() => ({}))) as Record<string, unknown>) : {};
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...real, ...shell }) });
  });
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        models: [{ id: "llama3.2", label: "Llama 3.2", enabled: true, is_local: true }],
        default_model_id: "llama3.2",
      }),
    }),
  );
  await page.route("**/api/v1/me/connector-credentials", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) })
      : route.continue(),
  );
}

for (const vp of [
  { name: "390", viewport: { width: 390, height: 844 }, hasTouch: true },
  { name: "1440", viewport: { width: 1440, height: 900 }, hasTouch: false },
]) {
  test.describe(`Settings index values at ${vp.name}`, () => {
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.use({ viewport: vp.viewport, hasTouch: vp.hasTouch });

    test("rows show their values; Sign out is the last thing, in red", async ({ page }) => {
      await mockSettingsInputs(page, { online_ai_allowed: false, email_connected: true, mailbox_count: 2 });
      await page.addInitScript(() => localStorage.removeItem("lumogis-theme"));
      await loginWithSmokeCredentials(page);
      await page.goto("/settings");
      const home = page.getByTestId("settings-home");
      await expect(home.getByRole("link", { name: "AI models, Llama 3.2 · at home only" })).toBeVisible();
      await expect(home.getByRole("link", { name: "Look and feel, System" })).toBeVisible();
      await expect(home.getByRole("link", { name: "Email, 2 mailboxes" })).toBeVisible();
      await expect(home.getByRole("link", { name: "Connected services, None yet · Add" })).toBeVisible();
      const last = home.getByRole("button").last();
      await expect(last).toHaveAccessibleName("Sign out");
      await expect(last).toHaveClass(/text-destructive/);
      if (vp.hasTouch) expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
    });

    test("Email is an Add row before a mailbox is set up", async ({ page }) => {
      await mockSettingsInputs(page, { email_connected: false, mailbox_count: 0 });
      await loginWithSmokeCredentials(page);
      await page.goto("/settings");
      const row = page.getByTestId("settings-home").getByRole("link", { name: "Email · Add your mailbox" });
      await expect(row).toBeVisible();
      await expect(row.getByText("Add", { exact: true })).toBeVisible();
    });
  });
}

test.describe("Look and feel, and the Settings subpage header", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("three preview cards; choosing Dark applies it", async ({ page }) => {
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/appearance");
    const group = page.getByRole("radiogroup", { name: "Theme" });
    await expect(group.getByRole("radio")).toHaveCount(3);
    await group.getByRole("radio", { name: "Dark" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await group.getByRole("radio", { name: "System" }).click();
  });

  test("390: /settings/profile has the round Settings back link left of a centred h1", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await loginWithSmokeCredentials(page);
    await page.goto("/settings/profile");
    // The phone tab bar has a "Settings" link too.
    const back = page.getByTestId("settings-layout").getByRole("link", { name: "Settings", exact: true });
    const h1 = page.locator("#lumogis-main h1").first();
    await expect(back).toBeVisible();
    await expect(h1).toBeVisible();
    const [b, h, main] = [await back.boundingBox(), await h1.boundingBox(), await page.locator("[data-settings-subpage]").boundingBox()];
    expect(b!.x + b!.width).toBeLessThanOrEqual(h!.x + 1);
    expect(Math.abs(h!.x + h!.width / 2 - (main!.x + main!.width / 2))).toBeLessThanOrEqual(24);
    expect(Math.abs(b!.y + b!.height / 2 - (h!.y + h!.height / 2))).toBeLessThanOrEqual(12);
  });
});

test.describe("page sweep in the Dark theme, admin at 1440 × 900", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.skip(!EXPECT_ADMIN, "Needs an admin smoke account: set LUMOGIS_E2E_EXPECT_ADMIN=1.");
  test.use({ viewport: { width: 1440, height: 900 } });
  test.setTimeout(300_000);

  test.beforeEach(async ({ page }) => {
    await mockPhoneData(page);
    await loginWithSmokeCredentials(page);
  });

  test("main routes, /search with results", async ({ page }) => {
    await chooseDark(page);
    await sweep(
      page,
      mainRoutes(PHONE_ROUTES).map((v) => ({ ...v, theme: "dark" as const, shot: `dark-1440-${v.url}` })),
      false,
    );
  });

  test("every Settings page and the Household views", async ({ page }) => {
    await chooseDark(page);
    await sweep(
      page,
      settingsVisits().map((v) => ({ ...v, theme: "dark" as const, shot: `dark-1440-${v.url}` })),
      false,
    );
  });

  test("the theme check reports a page that is not dark", async ({ page }) => {
    // No chooseDark: the page is in the System theme, so `data-theme` is absent.
    const problems = await visit(page, { url: "/settings", theme: "dark" }, false);
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain('data-theme is "(none)", expected "dark"');
  });
});

test.describe("page sweep in the Dark theme, member at 390 (touch)", () => {
  test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test.setTimeout(300_000);

  test("main pages, /search with results, and every Settings page a member sees", async ({ page }) => {
    await mockPhoneData(page);
    await chooseDark(page);
    await loginAs(page, memberCreds.email, memberCreds.password);
    await sweep(
      page,
      [
        ...mainRoutes(["/chat", "/search", "/documents", "/capture", "/settings"]),
        ...PHONE_MEMBER_SLUGS.map((s) => ({ url: `/settings/${s}`, title: PHONE_SETTINGS_TITLES[s] })),
      ].map((v) => ({ ...v, theme: "dark" as const, shot: `dark-390-${v.url}` })),
      true,
    );
  });
});

test.describe("Library rows on a phone", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("rows and the filter are 44 px, and a tap on the icon opens the document", async ({ page }) => {
    await mockPhoneData(page);
    await loginWithSmokeCredentials(page);
    await page.goto("/documents");
    const list = page.getByTestId("documents-list");
    await expect(list.getByRole("listitem")).toHaveCount(2);
    const first = list.getByRole("link").first();
    await expect(first).toBeVisible();
    expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
    // The link fills the row: a tap in its left padding, not the centre, still opens it.
    const box = (await first.boundingBox())!;
    await first.click({ position: { x: 8, y: box.height / 2 } });
    await expect(page).toHaveURL(new RegExp(`/documents/${PHONE_DOCUMENT_ID}$`));
  });
});

test.describe("the focus ring and the layer backdrop, as drawn", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  for (const t of [
    { name: "Dark", dark: true, ring: "rgb(255, 190, 84)" },
    { name: "Light", dark: false, ring: "rgb(154, 91, 0)" },
  ]) {
    test(`the focus ring is drawn solid in ${t.name}`, async ({ page }) => {
      await page.setViewportSize({ width: 1440, height: 900 });
      await mockPhoneData(page);
      if (t.dark) await chooseDark(page);
      else await page.addInitScript(() => localStorage.removeItem("lumogis-theme"));
      await loginWithSmokeCredentials(page);
      await page.goto("/documents");
      const row = page.getByTestId("documents-list").getByRole("link").first();
      await expect(row).toBeVisible({ timeout: 20_000 });
      await page.keyboard.press("Tab"); // keyboard modality, so :focus-visible applies
      await row.focus();
      const shadow = await row.evaluate((el) => getComputedStyle(el).boxShadow);
      expect(shadow, `the ring is "${shadow}"`).toContain(t.ring);
      // A translucent ring serialises with an alpha or a colour-mix. Tailwind's unused shadow
      // layers are fully transparent (`rgba(0, 0, 0, 0)`) and do not count.
      const layers = shadow.split(/,\s*(?![^(]*\))/).filter((l) => !l.startsWith("rgba(0, 0, 0, 0)"));
      expect(layers.length, shadow).toBeGreaterThan(0);
      for (const l of layers) expect(l, `a translucent layer in "${shadow}"`).not.toMatch(/rgba\(|color-mix|oklab/);
      await test.info().attach(`focus-${t.name.toLowerCase()}`, { body: await row.screenshot(), contentType: "image/png" });
    });
  }

  /** The alpha of `rgba(r, g, b, a)` or `rgb(r g b / a)`; 1 when there is none. */
  const alphaOf = (c: string): number => {
    const m = /rgba?\([^)]*?[,/]\s*([\d.]+)\s*\)/.exec(c);
    return m ? Number(m[1]) : 1;
  };

  for (const t of [
    { name: "Dark", dark: true },
    { name: "Light", dark: false },
  ]) {
    test(`a layer dims the page in ${t.name}`, async ({ page }) => {
      await page.setViewportSize({ width: 390, height: 844 });
      await mockPhoneData(page);
      if (t.dark) await chooseDark(page);
      else await page.addInitScript(() => localStorage.removeItem("lumogis-theme"));
      await loginWithSmokeCredentials(page);
      await page.goto("/chat");
      await page.getByRole("button", { name: "Chats" }).click();
      await expect(page.getByRole("dialog", { name: "Chats" })).toBeVisible();
      const colour = await page
        .locator("[data-slot=sheet-overlay]")
        .evaluate((el) => getComputedStyle(el).backgroundColor);
      if (t.dark) expect(alphaOf(colour), colour).toBeGreaterThanOrEqual(0.5);
      else expect(alphaOf(colour), colour).toBeCloseTo(0.1, 2);
    });
  }
});
