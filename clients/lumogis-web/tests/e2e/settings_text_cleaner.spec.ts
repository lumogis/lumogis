// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1128 — Settings → Text cleaner and what Settings → Privacy says about it, in a real browser
// at desktop and phone width: from the note on the privacy page to the cleaner's page, turned on,
// starting, on, and off again; and a computer with too little memory.
//
// `/me/shell`, `/settings` and the cleaner's routes are MOCKED, so this spec does NOT claim that a
// container starts: the release smoke test does that (`CLEANER-ON`, `CLEANER-OFF`).

import AxeBuilder from "@axe-core/playwright";
import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

type State = "off" | "starting" | "on" | "stopping";

class Mock {
  state: State = "off";
  lowMemory = false;
  posts: string[] = [];

  status(): Record<string, unknown> {
    const on = this.state === "off" && !this.lowMemory;
    const off = this.state === "on" || this.state === "starting";
    return {
      state: this.state,
      install_kind: "release",
      turn_on: { available: on, block: on ? null : this.lowMemory ? "low_memory" : "already_on" },
      turn_off: { available: off, block: off ? null : "already_off" },
      failed_code: null,
      needs_memory_gb: 14,
      has_memory_gb: this.lowMemory ? 8 : 32,
    };
  }
}

const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

async function setup(page: Page, mock: Mock): Promise<void> {
  await page.route("**/api/v1/me/shell", (r) =>
    r.fulfill(
      json({
        can_act: false,
        pending_approvals: 0,
        voice_available: false,
        online_ai_allowed: false,
        web_search_available: false,
      }),
    ),
  );
  await page.route("**/settings", async (r) => {
    if (r.request().resourceType() === "document") return r.fallback();
    return r.fulfill(
      json({
        privacy_mode: "allow_cleaned",
        privacy_effective: "allow_cleaned",
        privacy_choices: ["local_only", "allow_lookups", "allow_cleaned", "allow_cloud"],
        privacy_cleaned_offer: false,
        privacy_text_cleaner: mock.lowMemory ? "low_memory" : mock.state === "on" ? "on" : "off",
      }),
    );
  });
  await page.route("**/api/v1/hidden-names", (r) => r.fulfill(json({ names: [] })));
  await page.route("**/api/v1/admin/text-cleaner", (r) => r.fulfill(json(mock.status())));
  await page.route(/\/api\/v1\/admin\/text-cleaner\/(enable|disable)$/, (r) => {
    const verb = r.request().url().split("/").pop() ?? "";
    mock.posts.push(verb);
    mock.state = verb === "enable" ? "starting" : "stopping";
    return r.fulfill(json({ state: mock.state }, 202));
  });
}

/** Client-side navigation, as a click does (keeps the in-memory session). */
async function visit(page: Page, path: string): Promise<void> {
  await page.evaluate((p) => {
    window.history.pushState({}, "", p);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

async function readsWell(page: Page): Promise<void> {
  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" ")}`)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
}

for (const { label, size } of VIEWPORTS) {
  test.describe(`Settings → Text cleaner at ${label}`, () => {
    test.use({ viewport: size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("the privacy page leads to it; turning it on and off asks first", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await visit(page, "/settings/privacy");
      const note = page.getByTestId("cleaner-note");
      await expect(note).toContainText("The text cleaner is off, so no question can go online this way yet.");
      await readsWell(page);
      await note.getByRole("link", { name: "Text cleaner" }).click();
      await expect(page.getByText("The text cleaner is off.")).toBeVisible();
      await readsWell(page);

      await page.getByRole("button", { name: "Turn on", exact: true }).click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog).toContainText("It is needed for the privacy level Online AI, cleaned.");
      expect(mock.posts).toEqual([]);
      await dialog.getByRole("button", { name: "Yes, turn on" }).click();
      await expect(page.getByText(/^The text cleaner is starting\. The first time/)).toBeVisible();
      mock.state = "on";
      await expect(page.getByText("The text cleaner is on.", { exact: true })).toBeVisible({ timeout: 15_000 });

      await page.getByRole("button", { name: "Turn off", exact: true }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Yes, turn off" }).click();
      await expect(page.getByText("The text cleaner is turning off.").first()).toBeVisible();
      mock.state = "off";
      await expect(page.getByText("The text cleaner is off.")).toBeVisible({ timeout: 15_000 });
      expect(mock.posts).toEqual(["enable", "disable"]);
    });

    test("a computer with too little memory says so on both pages and has no button", async ({ page }) => {
      const mock = new Mock();
      mock.lowMemory = true;
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await visit(page, "/settings/privacy");
      await expect(page.getByTestId("cleaner-note")).toContainText("too little memory for the text cleaner");
      await visit(page, "/settings/text-cleaner");
      await expect(page.getByText(/needs a computer with 14 GB of memory\. This one has 8 GB/)).toBeVisible();
      await expect(page.getByRole("button", { name: "Turn on" })).toHaveCount(0);
    });
  });
}
