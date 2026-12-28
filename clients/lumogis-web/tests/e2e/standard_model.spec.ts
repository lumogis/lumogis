// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085 — the small-model warning on the setup page, the notice in the shell, and the standard
// model block on Settings → AI models, at desktop (1280) and phone (390) width.
//
// `/api/v1/setup/status`, `/api/v1/models` and the admin Ollama routes are MOCKED. Who gets the
// notice, what the computer check says and what a switch changes are decided by Core and proved by
// orchestrator tests; this spec asserts only what the page shows, which requests it sends and that
// it stays accessible and does not scroll sideways. Nothing is downloaded.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const expectAdmin =
  process.env.LUMOGIS_E2E_EXPECT_ADMIN === "1"
    ? ""
    : "Set LUMOGIS_E2E_EXPECT_ADMIN=1 (admin smoke user required).";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const TAG = "gemma4:12b-it-qat";

class Mock {
  gemmaInstalled = false;
  onGemma = false;
  sent: unknown[] = [];

  discovery(): Record<string, unknown> {
    return {
      local: [],
      catalog: [],
      suggestions: [],
      alias_map: { "llama3.2:3b": "llama", [TAG]: "gemma-standard" },
      embedding_model: "nomic-embed-text",
      default_model: null,
      standard: this.standard(),
    };
  }

  standard(): Record<string, unknown> {
    return {
      model_id: this.onGemma ? "gemma-standard" : "llama",
      label: this.onGemma ? "Gemma 4 12B" : "Llama 3.2 · 3B",
      source: this.onGemma ? "admin" : "first_run",
      reason: this.onGemma ? "admin" : "no_card",
      ...(this.onGemma ? {} : { notice: "small" }),
      check_reason: "no_card",
      card_too_small: false,
      gemma_installed: this.gemmaInstalled,
      small_installed: true,
    };
  }
}

async function routeMock(page: Page, mock: Mock): Promise<void> {
  await page.route(
    (u) => u.pathname === "/api/v1/models",
    (r) =>
      r.fulfill({
        json: {
          models: [
            { id: "llama", label: "Llama 3.2 · 3B", is_local: true, enabled: true, provider: "ollama", accepts_images: false },
          ],
          default_model_id: null,
          model_notice: mock.onGemma ? null : "small",
        },
      }),
  );
  await page.route("**/api/v1/admin/ollama/discovery", (r) => r.fulfill({ json: mock.discovery() }));
  await page.route("**/api/v1/admin/ollama/pull/jobs/active", (r) => r.fulfill({ json: { job: null } }));
  await page.route("**/api/v1/admin/ollama/pull/async", (r) => {
    mock.sent.push(r.request().postDataJSON());
    return r.fulfill({ status: 202, json: { status: "started", job_id: "mock-job" } });
  });
  await page.route("**/api/v1/admin/ollama/pull/jobs/mock-job", (r) => {
    mock.gemmaInstalled = true;
    return r.fulfill({
      json: {
        job_id: "mock-job",
        model_name: TAG,
        status: "succeeded",
        progress_pct: 100,
        status_message: null,
        error_message: null,
        qdrant_init_warning: null,
      },
    });
  });
  await page.route("**/api/v1/admin/ollama/standard", (r) => {
    mock.sent.push(r.request().postDataJSON());
    mock.onGemma = true;
    return r.fulfill({ json: mock.standard() });
  });
}

/** Client-side navigation, as a click does (keeps the in-memory session). */
async function visit(page: Page, path: string): Promise<void> {
  await page.evaluate((p) => {
    window.history.pushState({}, "", p);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

async function readsWell(page: Page, scope: string): Promise<void> {
  const axe = await new AxeBuilder({ page }).include(scope).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" ")}`)).toEqual([]);
  await expectNoPageHorizontalOverflow(page);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1085 standard model (${vp.label})`, () => {
    test.use({ viewport: vp.size });

    test("setup page: a computer that gets the small model is warned above the form", async ({ page }) => {
      await page.route(
        (u) => u.pathname === "/api/v1/setup/status",
        (r) => r.fulfill({ json: { needs_setup: true, small_model: true } }),
      );
      await page.goto("/setup");
      const warning = page.getByTestId("setup-small-model");
      await expect(warning.getByRole("heading", { name: "This Lumogis runs on a small AI model" })).toBeVisible({
        timeout: 30_000,
      });
      await expect(warning.getByRole("link", { name: "Graphics card guide" })).toBeVisible();
      const top = (await warning.boundingBox())!.y;
      expect(top).toBeLessThan((await page.getByTestId("setup-form").boundingBox())!.y);
      await readsWell(page, "[data-testid='setup-small-model']");
    });

    test("notice, then download Gemma and use it on the AI models page", async ({ page }) => {
      test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
      test.skip(!!expectAdmin, expectAdmin);
      const mock = new Mock();
      await routeMock(page, mock);
      await loginWithSmokeCredentials(page);

      const notice = page.getByRole("complementary", { name: "AI model" });
      await expect(notice).toContainText("Its answers will often be wrong");
      await readsWell(page, "[data-testid='lumogis-model-notice']");
      await notice.getByRole("link", { name: "See what this computer needs" }).click();
      await expect(page).toHaveURL(/\/settings\/models$/);
      await notice.getByRole("button", { name: "Dismiss" }).click();
      await expect(notice).toHaveCount(0);

      const block = page.locator('[data-slot="card"]').filter({
        has: page.getByRole("heading", { name: "Standard model", exact: true }),
      });
      // The page keeps the line after the notice is dismissed.
      await expect(block).toContainText("This Lumogis runs on a small AI model.");
      await block.getByRole("button", { name: "Download Gemma 4 12B" }).click();
      await block.getByRole("button", { name: "Use as the standard model" }).click();
      await expect(block).toContainText("Background work now uses Gemma 4 12B. So do Auto and speakers.");
      // The way back is offered on Gemma.
      await expect(block.getByRole("button", { name: "Use the small model" })).toBeVisible();
      expect(mock.sent).toEqual([{ name: TAG }, { model_id: "gemma-standard" }]);
      await readsWell(page, "[data-testid='models-view']");

      await visit(page, "/chat");
      await expect(page.getByTestId("lumogis-model-notice")).toHaveCount(0);
    });
  });
}
