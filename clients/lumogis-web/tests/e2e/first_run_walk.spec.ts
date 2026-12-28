// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1009 — the first run a household can finish, walked in a real browser at 1280 and 390:
// the tour (five plain steps, nothing to type; LUM-988 added "Use Lumogis on your phone"), the starter questions in an empty first chat,
// the (i) with its docs link, and Help in the menus.
//
// Runs in `chromium-smoke-shared-user`: the fresh lane's one admin is claimed once by
// `setup_first_admin.spec.ts`, so this walk cannot claim a second time. It uses the smoke user
// and resets onboarding + wow dismissal with the existing helpers, then puts both back to the
// state `loginWithSmokeCredentials` leaves (onboarding completed, wow not dismissed) so later
// specs in this serial lane see what they expect.
//
// NOT asserted here, on purpose (the vacuous-test principle): the download figures, "chat is
// ready" and the time left. They are computed in Core and proven by orchestrator
// test_ollama_model_install.py and the Vitest copy table; a CI stack either caches its models
// or runs with OLLAMA_SKIP_WAIT, so the cold download over a household line cannot be
// automated. The fixture rendering of that block is model_download_render.spec.ts.

import { test, expect, type Page } from "@playwright/test";

import { INSTALL_COPY } from "../../src/copy/install";
import {
  ensureOnboardingCompletedAt,
  resetOnboardingCompletedAt,
  resetWowDismissedAt,
} from "./e2e-postgres";
import {
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
  smokeEmail,
} from "./smoke-auth";

const DOCS_PREFIX = "https://github.com/lumogis/lumogis/blob/main/";
const HELP_START = `${DOCS_PREFIX}docs/help.md`;
const GENERAL_STARTERS = [
  "Plan five easy dinners for this week.",
  "Explain how a mortgage works in simple words.",
  "Help me write a polite note to a neighbour.",
];

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

/** A first-run person has no documents and no chats; fix both so the walk is deterministic. */
async function routeFirstRunLibrary(page: Page): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/v1/documents",
    (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: { documents: [] } })
        : route.continue(),
  );
  await page.route(
    (url) => url.pathname === "/api/v1/conversations",
    (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: { conversations: [] } })
        : route.continue(),
  );
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1009 first run walk (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.describe.configure({ mode: "serial" });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test.beforeEach(() => {
      resetOnboardingCompletedAt(smokeEmail);
      resetWowDismissedAt(smokeEmail);
    });

    test.afterAll(() => {
      if (!hasSmokeCreds) return;
      ensureOnboardingCompletedAt(smokeEmail);
      resetWowDismissedAt(smokeEmail);
    });

    test("the tour has five plain steps and asks for nothing", async ({ page }) => {
      await loginWithSmokeCredentials(page, { dismissOnboarding: false });
      const dialog = page.getByRole("dialog");
      await expect(dialog.getByRole("heading", { name: "Welcome" })).toBeVisible({ timeout: 30_000 });

      for (const heading of ["Add a first document", "Local or online AI", "Use Lumogis on your phone", "Done"]) {
        await expect(dialog.getByRole("textbox")).toHaveCount(0);
        const text = (await dialog.textContent()) ?? "";
        expect(text).not.toMatch(/API token/i);
        expect(text).not.toMatch(/server address/i);
        await dialog.getByRole("button", { name: /^next$/i }).click({ force: true });
        await expect(dialog.getByRole("heading", { name: heading })).toBeVisible();
        // The phone step's address and QR code load after its title, and the centred dialog grows
        // and moves Next: wait for the step to settle, or the forced click lands where the button
        // was. A loopback page (CI) shows the "can't open localhost" line instead of a code.
        if (heading === "Use Lumogis on your phone") {
          await expect(
            dialog.getByRole("img", { name: /^QR code for / }).or(dialog.getByText(INSTALL_COPY.tourNoAddress)),
          ).toBeVisible({ timeout: 15_000 });
        }
      }
      await expect(dialog.getByText("Help is in the menu, and the (i) on each page explains it.")).toBeVisible();
      await dialog.getByRole("button", { name: /^done$/i }).click({ force: true });
      await expect(page.getByRole("dialog")).toHaveCount(0, { timeout: 30_000 });
    });

    test("an empty first chat shows starter questions", async ({ page }) => {
      await routeFirstRunLibrary(page);
      await loginWithSmokeCredentials(page);
      await page.goto("/chat");
      const gate = page.getByTestId("wow-gate");
      await expect(gate).toBeVisible({ timeout: 30_000 });
      for (const q of GENERAL_STARTERS) {
        await expect(gate.getByRole("button", { name: q })).toBeVisible();
      }
      // The library note follows the chips on an empty library (LUM-1047 fix pass: one line).
      await expect(page.getByTestId("chat-library-note")).toBeVisible();
    });

    test("the (i) links to the help pages, and Help is in the menu", async ({ page }) => {
      await loginWithSmokeCredentials(page);
      await page.goto("/search");
      await page.getByRole("button", { name: "About Search" }).click();
      const more = page.getByRole("link", { name: /More in the help pages/ });
      await expect(more).toBeVisible();
      expect(await more.getAttribute("href")).toMatch(new RegExp(`^${DOCS_PREFIX.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")}`));
      expect(await more.getAttribute("target")).toBe("_blank");
      await page.keyboard.press("Escape");

      if (vp.label === "1280") {
        await page.getByRole("button", { name: "Account menu" }).click();
        const help = page.getByRole("menuitem", { name: /^Help/ });
        await expect(help).toBeVisible();
        expect(await help.getAttribute("href")).toBe(HELP_START);
        expect(await help.getAttribute("target")).toBe("_blank");
      } else {
        // The More sheet exists when Email, Approvals or both apply. On a bare install
        // Settings is the fifth tab and there is no More; the (i) above is the way to Help.
        const moreTab = page.getByRole("button", { name: /^More/ });
        if ((await moreTab.count()) > 0) {
          await moreTab.click();
          const help = page.getByRole("dialog", { name: "More" }).getByRole("link", { name: /^Help/ });
          await expect(help).toBeVisible();
          expect(await help.getAttribute("href")).toBe(HELP_START);
          expect(await help.getAttribute("target")).toBe("_blank");
        } else {
          test.info().annotations.push({
            type: "note",
            description: "no More sheet on this install (Settings is the fifth tab)",
          });
        }
      }
    });
  });
}
