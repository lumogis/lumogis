// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1061 — Settings slice 1: five groups, one AI models page, optional parts only
// when set up, the admin Apps page, old addresses landing on their page and section,
// and new chats starting with the household default. Runs at 390 × 844 (touch) and
// 1440 × 900.
//
// Vacuous-test boundary: the fit badge, the member counts, the "set up" flags and
// the household-default rule are computed on the server and tested in pytest
// (test_ollama_discovery.py, test_api_v1_admin_apps.py, test_me_shell.py,
// test_default_model.py). Here `me/shell`, `/api/v1/models`, admin discovery and
// `/api/v1/admin/apps` are mocked; this spec checks layout, rows, names and redirects.
//
// Navigation after sign-in is client-side (`visit`), as a click is: it keeps the
// in-memory session and works the same behind Caddy and the Vite dev server.
//
// The member describe needs DEMO_MEMBER_*; it skips without them, and a skipped
// member describe does not satisfy "as member" for LUM-1061's Done.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";
import { TOUCH_TARGET_ASSERTED, touchTargetProblems } from "./sweep";
import { hasTwoUserCreds, loginAs, memberCreds, twoUserCredsSkipMessage } from "./two-user-auth";

const GB = 1e9;

type Flags = { email_connected: boolean; calendar_on: boolean; feeds_on: boolean; paperless_on: boolean; knowledge_graph_on: boolean; connected_apps_on: boolean };
const OFF: Flags = { email_connected: false, calendar_on: false, feeds_on: false, paperless_on: false, knowledge_graph_on: false, connected_apps_on: false };
const ON: Flags = { email_connected: true, calendar_on: true, feeds_on: true, paperless_on: true, knowledge_graph_on: true, connected_apps_on: true };

const MODELS = {
  models: [
    { id: "alpha", label: "Alpha", is_local: true, enabled: true, provider: "ollama", accepts_images: false },
    { id: "bravo", label: "Bravo", is_local: true, enabled: true, provider: "ollama", accepts_images: false },
    { id: "charlie", label: "Charlie", is_local: true, enabled: true, provider: "ollama", accepts_images: false },
  ],
  default_model_id: "bravo",
};

const DISCOVERY = {
  local: [
    { name: "llama3.2:3b", size: 2 * GB, display_name: "Llama 3.2 · 3B", memory_needed_bytes: 3.07 * GB, fit: "fits" },
    { name: "llama3.1:8b", size: 4.9 * GB, display_name: "Llama 3.1 · 8B", memory_needed_bytes: 5.97 * GB, fit: "too_big" },
    { name: "nomic-embed-text:latest", size: 0.27 * GB, display_name: "Nomic Embed Text", memory_needed_bytes: 1.3 * GB, fit: "fits" },
  ],
  catalog: [],
  alias_map: { "llama3.2:3b": "llama" },
  embedding_model: "nomic-embed-text",
  default_model: "llama",
  machine_memory_bytes: 8.3 * GB,
  suggestions: [
    { name: "llama3.2:3b", display_name: "Llama 3.2 · 3B", description: "Small and quick. New installs start with this one.", size_bytes: 2 * GB, memory_needed_bytes: 3.07 * GB, fit: "fits", installed: true },
    { name: "qwen3:4b", display_name: "Qwen 3 · 4B", description: "A little larger, and at home in many languages.", size_bytes: 2.5 * GB, memory_needed_bytes: 3.57 * GB, fit: "tight", installed: false },
    { name: "gemma3:4b", display_name: "Gemma 3 · 4B", description: "Can also look at photos you add to a chat.", size_bytes: 3.3 * GB, memory_needed_bytes: 4.37 * GB, fit: "too_big", installed: false },
    { name: "llama3.1:8b", display_name: "Llama 3.1 · 8B", description: "Larger and slower; best on a computer with 16 GB of memory.", size_bytes: 4.9 * GB, memory_needed_bytes: 5.97 * GB, fit: "too_big", installed: true },
  ],
};

const APPS = {
  parts: [
    { id: "email", status: "set_up", members_set_up: 2 },
    { id: "feeds", status: "set_up", members_set_up: 1 },
    { id: "paperless", status: "not_set_up", members_set_up: 0 },
    { id: "knowledge_graph", status: "not_set_up", members_set_up: null },
    { id: "voice", status: "not_installed", members_set_up: null },
  ],
};

type Level = "local_only" | "allow_lookups" | "allow_cloud";
const CHOICES: Record<Level, Level[]> = {
  local_only: ["local_only"],
  allow_lookups: ["local_only", "allow_lookups"],
  allow_cloud: ["local_only", "allow_lookups", "allow_cloud"],
};

/** `privacy` mocks the caller's own privacy level; `null` leaves the real one. */
async function mockAll(page: Page, flags: Flags, privacy: Level | null = null): Promise<void> {
  const json = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/v1/me/shell", (r) =>
    r.fulfill(json({ can_act: false, pending_approvals: 0, voice_available: false, online_ai_allowed: false, web_search_available: false, ...flags })),
  );
  await page.route("**/api/v1/hidden-names", (r) => r.fulfill(json({ names: [] })));
  await page.route("**/api/v1/models", (r) => r.fulfill(json(MODELS)));
  await page.route("**/api/v1/admin/ollama/discovery", (r) => r.fulfill(json(DISCOVERY)));
  await page.route("**/api/v1/admin/ollama/pull/jobs/active", (r) => r.fulfill(json({ job: null })));
  await page.route("**/api/v1/admin/apps", (r) => r.fulfill(json(APPS)));
  // The secure-address notice depends on the host's network (a dev host with a working
  // address shows a long link at 390 px); it is not this spec's subject.
  await page.route("**/api/v1/secure-address", (r) => r.fulfill(json({ url: null })));
  if (privacy !== null) {
    await page.route("**/api/v1/me/privacy-mode", (r) =>
      r.fulfill(
        json({
          instance: { privacy_mode: privacy, privacy_effective: privacy },
          user_restriction: "inherit",
          privacy_effective: privacy,
          choices: CHOICES[privacy],
        }),
      ),
    );
  }
}

/** Client-side navigation, as a click does (keeps the in-memory session). */
async function visit(page: Page, path: string): Promise<void> {
  await page.evaluate((p) => {
    window.history.pushState({}, "", p);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

/** The Settings rows this viewer sees: the index on a phone, the menu on a wide screen. */
function rows(page: Page, wide: boolean) {
  return wide
    ? page.getByRole("navigation", { name: "Settings" }).getByRole("link")
    : page.getByTestId("settings-home").getByRole("list").getByRole("link");
}

async function axeClean(page: Page): Promise<void> {
  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  const serious = axe.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(serious, JSON.stringify(serious, null, 2)).toHaveLength(0);
}

const SIZES = [
  { name: "phone 390", wide: false, use: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true } },
  { name: "wide 1440", wide: true, use: { viewport: { width: 1440, height: 900 } } },
] as const;

for (const size of SIZES) {
  test.describe(`LUM-1061 Settings structure — admin, ${size.name}`, () => {
    test.use(size.use);
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("flags off: five groups in order, Add rows for Email, Calendar and Feeds, no Paperless, graph or AI apps, 28 rows", async ({ page }) => {
      await mockAll(page, OFF);
      await loginWithSmokeCredentials(page);
      await visit(page, size.wide ? "/settings/profile" : "/settings");
      const scope = size.wide ? page.getByRole("navigation", { name: "Settings" }) : page.getByTestId("settings-home");
      await expect(scope.getByRole("heading", { level: 2 })).toHaveText(["You", "AI models", "Privacy and data", "Apps", "Household"]);
      await expect(scope.getByRole("link", { name: /Email · Add your mailbox/ })).toBeVisible();
      await expect(scope.getByRole("link", { name: /Calendar · Add/ })).toBeVisible();
      await expect(scope.getByRole("link", { name: /Feeds and web pages · Add/ })).toBeVisible();
      await expect(scope.getByRole("link", { name: /^Paperless/ })).toHaveCount(0);
      await expect(scope.getByRole("link", { name: /^Knowledge graph/ })).toHaveCount(0);
      await expect(scope.getByRole("link", { name: /^Connected AI apps/ })).toHaveCount(0);
      await expect(scope.getByText("Advanced")).toHaveCount(0);
      await expect(rows(page, size.wide)).toHaveCount(28);
    });

    test("flags on: Email, Feeds and web pages, Paperless, Knowledge graph and AI apps rows, 31 rows", async ({ page }) => {
      await mockAll(page, ON);
      await loginWithSmokeCredentials(page);
      await visit(page, size.wide ? "/settings/profile" : "/settings");
      for (const name of [/^Email$|^Email\b(?! ·)/, /^Feeds and web pages(?! ·)/, /^Paperless/, /^Knowledge graph/, /^Connected AI apps/]) {
        await expect(rows(page, size.wide).filter({ hasText: name }).first()).toBeVisible();
      }
      await expect(rows(page, size.wide)).toHaveCount(31);
    });

    test("old addresses land on their page and section", async ({ page }) => {
      await mockAll(page, ON);
      await loginWithSmokeCredentials(page);
      const cases: Array<[string, RegExp, string]> = [
        ["/settings/ai-services", /\/settings\/models$/, "AI models"],
        ["/admin/privacy-mode", /\/settings\/privacy$/, "Privacy"],
        ["/admin/search-settings", /\/settings\/models$/, "AI models"],
        ["/settings/sources", /\/settings\/feeds$/, "Feeds and web pages"],
        ["/me/email-labels", /\/settings\/email#labels$/, "Email"],
        ["/settings/what-matters", /\/settings\/email#what-matters$/, "Email"],
        ["/settings/data-check", /\/settings\/health#data-check$/, "Health and backups"],
      ];
      for (const [from, to, title] of cases) {
        await visit(page, from);
        await expect(page, from).toHaveURL(to);
        await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
      }
      // Sections land in view below the sticky header.
      await visit(page, "/me/email-labels");
      await expect(page.locator("#labels")).toBeInViewport({ timeout: 15_000 });
      await visit(page, "/settings/data-check");
      await expect(page.locator("#data-check")).toBeInViewport({ timeout: 15_000 });
    });

    test("AI models page: default picker, models with Remove, four suggestions, ratings; no overflow, axe clean", async ({ page }) => {
      await mockAll(page, ON);
      await loginWithSmokeCredentials(page);
      await visit(page, "/settings/models");
      await expect(page.getByRole("combobox", { name: "New chats start with" })).toContainText("Bravo");
      const models = page.getByRole("list", { name: "Models on this computer" });
      await expect(models.getByRole("button", { name: "Remove Llama 3.2 · 3B" })).toBeVisible();
      await expect(models.getByText("Too big for this computer")).toBeVisible();
      await expect(models).not.toContainText(/nomic|embed/i);
      await expect(page.getByRole("list", { name: "Models you can add" }).getByRole("listitem")).toHaveCount(4);
      await expect(page.getByLabel("Other model")).toBeVisible();
      await expect(page.getByRole("region", { name: "How answers were rated" })).toBeVisible();
      await expect(page.getByText("Better search ranking").first()).toBeVisible();
      await expectNoPageHorizontalOverflow(page);
      await axeClean(page);
    });

    test("Privacy page: four privacy levels, no lock, the not-covered line", async ({ page }) => {
      await mockAll(page, ON);
      await loginWithSmokeCredentials(page);
      await visit(page, "/settings/privacy");
      await expect(page.getByRole("heading", { level: 1, name: "Privacy" })).toBeVisible();
      const group = page.getByRole("radiogroup", { name: "Household privacy level" });
      await expect(group.getByRole("radio")).toHaveCount(4);
      for (const name of [/^Local only/, /^Local AI \+ online lookups/, /^Online AI, cleaned/, /^Online AI allowed/]) {
        await expect(group.getByRole("radio", { name })).toBeVisible();
      }
      await expect(page.getByText(/lock/i)).toHaveCount(0);
      await expect(page.getByText(/^Privacy levels do not cover connections an admin sets up/)).toBeVisible();
      await expectNoPageHorizontalOverflow(page);
      await axeClean(page);
    });

    test("Apps page: five parts; the graph page still opens with the menu row hidden", async ({ page }) => {
      await mockAll(page, OFF);
      await loginWithSmokeCredentials(page);
      await visit(page, "/settings/apps");
      const list = page.getByRole("list", { name: "Parts of Lumogis" });
      await expect(list.getByRole("listitem")).toHaveCount(5);
      await expect(list).toContainText("Set up by 2 members");
      await expect(list).toContainText("Not installed on this server");
      await expectNoPageHorizontalOverflow(page);
      await axeClean(page);
      if (!size.wide) {
        // LUM-1082: the action links and "How to add it" are 44 px on a phone. Counted and
        // visible first, because the size check skips an element that measures 0 × 0.
        await expect(page.getByTestId("settings-apps-action")).toHaveCount(4);
        await expect(page.getByTestId("settings-apps-action").first()).toBeVisible();
        await expect(page.getByTestId("settings-apps-howto")).toHaveCount(1);
        await expect(page.getByTestId("settings-apps-howto")).toBeVisible();
        expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
        // The guide link sits inside a sentence, so it stays inline and is not asserted.
        await page.getByTestId("settings-apps-howto").click();
        await expect(page.getByRole("link", { name: "speech-to-text guide" })).toBeVisible();
      }
      await page.getByRole("link", { name: "Turn on: Knowledge graph" }).click();
      await expect(page).toHaveURL(/\/settings\/knowledge-graph$/);
      await expect(page.getByRole("heading", { level: 1, name: "Knowledge graph" })).toBeVisible();
    });

    // Registered at 390 only, not skipped (the skip allowlist rule above).
    if (!size.wide) {
      test("Profile: Copy is 44 px on a phone", async ({ page }) => {
        await mockAll(page, OFF);
        await loginWithSmokeCredentials(page);
        await visit(page, "/settings/profile");
        // Copy sits in the closed "Technical details"; hidden, it measures 0 × 0 and the size
        // check would skip it, so open it and see the button first.
        await page.getByText("Technical details").click();
        await expect(page.getByTestId("metadata-copy")).toBeVisible();
        expect(await touchTargetProblems(page, TOUCH_TARGET_ASSERTED)).toEqual([]);
      });
    }

    // The New chat button sits in the wide-screen chat panel, so this test exists only at
    // 1440. Not registered at 390, rather than skipped: the full run's skip check
    // (scripts/playwright-skip-summary.mjs) fails on any skip that is not on its allowlist.
    if (size.wide) {
      test("a new chat starts with the household default; New chat keeps a picked model until you leave", async ({ page }) => {
        await mockAll(page, ON);
        await loginWithSmokeCredentials(page);
        await visit(page, "/chat");
        const model = page.getByRole("combobox", { name: "Model" });
        // Default is the second alphabetically, so "first enabled" would read Alpha.
        await expect(model).toHaveValue("bravo", { timeout: 30_000 });
        await page.getByRole("button", { name: "New chat" }).first().click();
        await expect(model).toHaveValue("bravo");
        await model.selectOption("charlie");
        await page.getByRole("button", { name: "New chat" }).first().click();
        await expect(model).toHaveValue("charlie"); // LUM-1013 carry-over, named in the help line
        await visit(page, "/settings/profile");
        await visit(page, "/chat");
        await expect(page.getByRole("combobox", { name: "Model" })).toHaveValue("bravo", { timeout: 30_000 });
      });
    }
  });

  test.describe(`LUM-1061 Settings structure — member, ${size.name}`, () => {
    test.use(size.use);
    test.skip(!hasTwoUserCreds, twoUserCredsSkipMessage);

    test("no Household group, no Apps row; Email Add row; the graph page is read-only", async ({ page }) => {
      await mockAll(page, { ...OFF, knowledge_graph_on: true });
      await loginAs(page, memberCreds.email, memberCreds.password);
      await visit(page, size.wide ? "/settings/profile" : "/settings");
      const scope = size.wide ? page.getByRole("navigation", { name: "Settings" }) : page.getByTestId("settings-home");
      await expect(scope.getByRole("heading", { level: 2 })).toHaveText(["You", "AI models", "Privacy and data", "Apps"]);
      await expect(scope.getByRole("link", { name: /^Apps/ })).toHaveCount(0);
      await expect(scope.getByRole("link", { name: /Email · Add your mailbox/ })).toBeVisible();
      await scope.getByRole("link", { name: /^Knowledge graph/ }).click();
      await expect(page.getByText(/The knowledge graph is on\./)).toBeVisible();
      await expect(page.getByRole("button", { name: /Turn (on|off)/ })).toHaveCount(0);
    });

    test("Privacy page: a member at the middle level chooses between two levels", async ({ page }) => {
      await mockAll(page, OFF, "allow_lookups");
      await loginAs(page, memberCreds.email, memberCreds.password);
      await visit(page, "/settings/privacy");
      await expect(page.getByRole("heading", { level: 1, name: "Privacy" })).toBeVisible();
      const group = page.getByRole("radiogroup", { name: "Your privacy level" });
      await expect(group.getByRole("radio")).toHaveCount(2);
      await expect(group.getByRole("radio", { name: /^Local only/ })).toBeVisible();
      await expect(group.getByRole("radio", { name: /^Local AI \+ online lookups/ })).toBeVisible();
      await expectNoPageHorizontalOverflow(page);
      await axeClean(page);
    });

    test("Privacy page: at Local only a member reads one sentence and has nothing to choose", async ({ page }) => {
      await mockAll(page, OFF, "local_only");
      await loginAs(page, memberCreds.email, memberCreds.password);
      await visit(page, "/settings/privacy");
      await expect(page.getByText("Your household's privacy level is Local only, so nothing you ask leaves this computer.")).toBeVisible();
      await expect(page.getByRole("radio")).toHaveCount(0);
    });

    test("AI models page: the default as text, no picker, Remove or Add; the level is on Privacy", async ({ page }) => {
      await mockAll(page, OFF, "local_only");
      await loginAs(page, memberCreds.email, memberCreds.password);
      await visit(page, "/settings/models");
      await expect(page.getByText("New chats start with Bravo. You can pick another model in each chat.")).toBeVisible();
      await expect(page.getByRole("combobox", { name: "New chats start with" })).toHaveCount(0);
      await expect(page.getByRole("button", { name: /^Remove / })).toHaveCount(0);
      await expect(page.getByText("Add a model")).toHaveCount(0);
      await expect(page.getByRole("link", { name: "Settings → Privacy" })).toBeVisible();
      await expect(page.getByRole("textbox")).toHaveCount(0);
      await expectNoPageHorizontalOverflow(page);
      await axeClean(page);
    });
  });
}
