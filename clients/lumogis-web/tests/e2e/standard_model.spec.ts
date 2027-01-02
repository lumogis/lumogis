// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085 — a home without a model on this computer: the setup page, the notice in the shell, the
// standard model block on Settings → AI models, and what chat sends, at desktop (1280) and phone
// (390) width.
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

const AUTO_OFF = { id: "auto", label: "Auto", is_local: false, enabled: false, provider: "lumogis", accepts_images: false };
const GEMMA = { id: "gemma-standard", label: "Gemma 4 12B", is_local: true, enabled: true, provider: "ollama", accepts_images: true };
const CLAUDE = { id: "claude", label: "Claude", is_local: false, enabled: true, provider: "anthropic", accepts_images: true };

class Mock {
  gemmaInstalled = false;
  onGemma = false;
  /** An online model is on, while Auto is listed as off. */
  online = false;
  sent: unknown[] = [];

  models(): Record<string, unknown> {
    const local = this.onGemma ? [GEMMA] : [];
    const auto = { ...AUTO_OFF, enabled: this.onGemma };
    return {
      models: [auto, ...local, ...(this.online ? [CLAUDE] : [])],
      default_model_id: null,
      model_notice: this.onGemma || this.online ? null : "none",
    };
  }

  discovery(): Record<string, unknown> {
    return {
      local: [],
      catalog: [],
      suggestions: [],
      alias_map: { [TAG]: "gemma-standard" },
      embedding_model: "nomic-embed-text",
      standard: this.standard(),
    };
  }

  standard(): Record<string, unknown> {
    return {
      ...(this.onGemma ? { model_id: "gemma-standard", label: "Gemma 4 12B" } : { notice: "none" }),
      source: this.onGemma ? "admin" : "first_run",
      reason: this.onGemma ? "admin" : "no_card",
      check_reason: "no_card",
      card_too_small: false,
      gemma_installed: this.gemmaInstalled,
    };
  }
}

async function routeMock(page: Page, mock: Mock): Promise<void> {
  await page.route(
    (u) => u.pathname === "/api/v1/models",
    (r) => r.fulfill({ json: mock.models() }),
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
    const body = r.request().postDataJSON() as { model_id: string | null };
    mock.sent.push(body);
    mock.onGemma = body.model_id === "gemma-standard";
    return r.fulfill({ json: mock.standard() });
  });
}

async function readsWell(page: Page, scope: string): Promise<void> {
  const axe = await new AxeBuilder({ page }).include(scope).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" ")}`)).toEqual([]);
  await expectNoPageHorizontalOverflow(page);
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1085 standard model (${vp.label})`, () => {
    test.use({ viewport: vp.size });

    test("setup page: a computer without a card is told so above the form", async ({ page }) => {
      await page.route(
        (u) => u.pathname === "/api/v1/setup/status",
        (r) => r.fulfill({ json: { needs_setup: true, no_local_model: "no_card" } }),
      );
      await page.goto("/setup");
      const warning = page.getByTestId("setup-no-model");
      await expect(warning.getByRole("heading", { name: "No AI model yet" })).toBeVisible({ timeout: 30_000 });
      await expect(warning).toContainText("NVIDIA graphics card with at least 8 GB");
      await expect(warning).toContainText("Nothing goes online until you do.");
      await expect(warning.getByRole("link", { name: "Graphics card guide" })).toBeVisible();
      const top = (await warning.boundingBox())!.y;
      expect(top).toBeLessThan((await page.getByTestId("setup-form").boundingBox())!.y);
      await readsWell(page, "[data-testid='setup-no-model']");
    });

    test("notice, then download Gemma, use it and stop using it on the AI models page", async ({ page }) => {
      test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
      test.skip(!!expectAdmin, expectAdmin);
      const mock = new Mock();
      await routeMock(page, mock);
      await loginWithSmokeCredentials(page);

      const notice = page.getByRole("complementary", { name: "AI model" });
      await expect(notice).toContainText("Chat has nothing to answer with");
      await expect(notice.getByRole("link", { name: "Settings → Privacy" })).toBeVisible();
      await readsWell(page, "[data-testid='lumogis-model-notice']");
      await notice.getByRole("link", { name: "Settings → AI models" }).click();
      await expect(page).toHaveURL(/\/settings\/models$/);

      const block = page.locator('[data-slot="card"]').filter({
        has: page.getByRole("heading", { name: "Standard model", exact: true }),
      });
      await expect(block).toContainText("This home has no standard model.");
      await expect(block).toContainText("Sorting and drafting email");
      await readsWell(page, "[data-testid='models-view']");
      await notice.getByRole("button", { name: "Dismiss" }).click();
      await expect(notice).toHaveCount(0);

      await block.getByRole("button", { name: "Download Gemma 4 12B" }).click();
      await block.getByRole("button", { name: "Use as the standard model" }).click();
      await expect(block).toContainText("Background work now uses Gemma 4 12B. So do Auto and speakers.");
      await readsWell(page, "[data-testid='models-view']");

      await block.getByRole("button", { name: "Stop using Gemma 4 12B" }).click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog).toContainText("The download stays on this computer");
      await expect(dialog).toContainText("Auto then answers online for everyone whose privacy level allows it.");
      await dialog.getByRole("button", { name: "Stop using Gemma 4 12B" }).click();
      await expect(block).toContainText("This home has no standard model.");
      expect(mock.sent).toEqual([{ name: TAG }, { model_id: "gemma-standard" }, { model_id: null }]);
    });

    test("chat with Auto listed as off and an online model on: the request names auto", async ({ page }) => {
      test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
      const mock = new Mock();
      mock.online = true;
      await routeMock(page, mock);
      const bodies: Array<{ model: string }> = [];
      await page.route("**/api/v1/chat/completions", (r) => {
        bodies.push(r.request().postDataJSON() as { model: string });
        return r.fulfill({ status: 503, json: { detail: { error: "local_ai_unreachable" } } });
      });
      await loginWithSmokeCredentials(page);
      const box = page.getByRole("textbox", { name: "Message" });
      await box.fill("Hello?");
      await box.press("Enter");
      await expect(page.getByText("Lumogis can't reach the AI on this computer right now.").first()).toBeVisible();
      expect(bodies.map((b) => b.model)).toEqual(["auto"]);
      await expectNoPageHorizontalOverflow(page);
    });
  });
}
