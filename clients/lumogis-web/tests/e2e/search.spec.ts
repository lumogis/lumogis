// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1011 — the Search page in a real browser, at desktop and phone width.
//
// What this spec does NOT prove, on purpose (the vacuous-test principle): ranking, scope
// filtering and the knowledge-graph name match are computed on the server and proven in pytest
// (orchestrator/tests/test_api_v1_kg.py and the memory search tests). The filter and badge logic,
// the no-hits, degraded and memory-search-down states are Vitest cases
// (tests/features/memory/SearchPage.test.tsx). The responses here are MOCKS: this spec asserts
// only what the browser renders: that the page lays out at both widths without sideways
// scrolling, and that expanding an entity hit opens its card.

import { test, expect, type Page, type Route } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const ENTITY_ID = "33333333-3333-4333-8333-333333333333";
const ENTITY_NAME = "Garage Roof Project";
const QUERY = "roof";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

function json(route: Route, body: unknown): Promise<void> {
  return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
}

const entityCard = {
  entity_id: ENTITY_ID,
  name: ENTITY_NAME,
  type: "PROJECT",
  aliases: ["roof repair"],
  summary: "The roof over the garage, quoted last spring.",
  sources: [],
  scope: "personal",
  owner_user_id: null,
  share_status: "personal",
  is_owner: true,
  version: 1,
};

async function mockSearch(page: Page): Promise<void> {
  await page.route("**/api/v1/memory/search**", (route) =>
    json(route, {
      hits: [
        {
          id: "mem-roof-1",
          title: "Garage roof quote",
          snippet: "They quoted 2,400 for the garage roof last spring.",
          scope: "personal",
          source: "conversation",
          score: 0.82,
        },
      ],
      degraded: false,
      reason: null,
    }),
  );
  await page.route("**/api/v1/kg/search**", (route) => json(route, { entities: [entityCard] }));
  // The card panel also fetches the entity and its relations when a hit is expanded.
  await page.route(`**/api/v1/kg/entities/${ENTITY_ID}/related**`, (route) => json(route, { related: [] }));
  await page.route(`**/api/v1/kg/entities/${ENTITY_ID}`, (route) => json(route, entityCard));
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1011 search (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("S1 memory and entity hits render, and the page has no horizontal overflow", async ({ page }) => {
      await mockSearch(page);
      await loginWithSmokeCredentials(page);
      await page.goto("/search");
      await page.getByLabel("Search query").fill(QUERY);

      await expect(page.getByText("Garage roof quote")).toBeVisible({ timeout: 15_000 });
      await expect(page.getByRole("button", { name: new RegExp(`^${ENTITY_NAME}`) })).toBeVisible();

      // `document.body` form on purpose: the `documentElement` form reads 0 under overflow-x: hidden.
      const overflow = await page.evaluate(() => document.body.scrollWidth - document.body.clientWidth);
      expect(overflow).toBeLessThanOrEqual(1);
    });

    test("S5 an entity hit expands its card", async ({ page }) => {
      await mockSearch(page);
      await loginWithSmokeCredentials(page);
      await page.goto("/search");
      await page.getByLabel("Search query").fill(QUERY);

      const hit = page.getByRole("button", { name: new RegExp(`^${ENTITY_NAME}`) });
      await expect(hit).toBeVisible({ timeout: 15_000 });
      await expect(hit).toHaveAttribute("aria-expanded", "false");
      await hit.click();
      await expect(hit).toHaveAttribute("aria-expanded", "true");
      await expect(page.getByText("The roof over the garage, quoted last spring.")).toBeVisible({
        timeout: 15_000,
      });
    });
  });
}
