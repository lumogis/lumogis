// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-581 — single-user household entity share lifecycle on /search
// (publish → "Shared" badge → "Shared with household" filter → unshare reverts).
// Requires live stack + smoke credentials (same contract as documents.spec.ts).
//
// Hybrid pattern (same as documents.spec.ts): real smoke login + stateful
// page.route mocks for the KG search / entity read / entity publish routes, so
// the full owner UI flow is asserted deterministically without a live Qdrant
// projection or a second household member. (Two-user cross-visibility and the
// derived share_status/is_owner contract are proven in the pytest integration
// test tests/integration/test_household_sharing.py S15–S17.)

import { test, expect, type Page, type Route } from "@playwright/test";

import {
  hasSmokeCreds,
  loginWithSmokeCredentials,
  smokeCredsSkipMessage,
} from "./smoke-auth";

const SHARED_ENTITY_ID = "ent-shared-0581";
const OTHER_ENTITY_ID = "ent-other-0581";
const SHARED_ENTITY_NAME = "Acme Corporation";
const OTHER_ENTITY_NAME = "Private Contact";
const QUERY = "corp";

type EntityShareStatus = "personal" | "shared";

interface ShareMockState {
  sharedStatus: EntityShareStatus;
}

function entityCard(
  entityId: string,
  name: string,
  shareStatus: EntityShareStatus,
): Record<string, unknown> {
  return {
    entity_id: entityId,
    name,
    type: "organization",
    aliases: [],
    summary: null,
    sources: [],
    // Owner keeps the personal source row (owner-projection collapse); only
    // share_status flips — mirrors the backend derivation for the owner.
    scope: "personal",
    owner_user_id: null,
    share_status: shareStatus,
    is_owner: true,
  };
}

async function mockEntityShareRoutes(page: Page, state: ShareMockState): Promise<void> {
  // Documents — keep them empty so the entries are the only surface.
  await page.route("**/api/v1/documents/search**", async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ hits: [], degraded: false, reason: null }),
    });
  });

  // KG search — the target entity (current lifecycle state) + a control that
  // is never shared, so the "Shared with household" filter is meaningful.
  await page.route("**/api/v1/kg/search**", async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        entities: [
          entityCard(SHARED_ENTITY_ID, SHARED_ENTITY_NAME, state.sharedStatus),
          entityCard(OTHER_ENTITY_ID, OTHER_ENTITY_NAME, "personal"),
        ],
      }),
    });
  });

  // Connections — the entry page fetches this alongside the entity; keep it empty (LUM-196).
  await page.route(
    `**/api/v1/kg/entities/${SHARED_ENTITY_ID}/connections**`,
    async (route: Route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ connections: [], total: 0, truncated: false }),
      });
    },
  );

  // The entry page also lists where the entry is mentioned and its merge history.
  await page.route(`**/api/v1/kg/entities/${SHARED_ENTITY_ID}/mentions**`, async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ mentions: [], counts: { document: 0, chat: 0, ai_tool: 0, note: 0 }, total: 0 }),
    });
  });
  await page.route(`**/api/v1/kg/entities/${SHARED_ENTITY_ID}/history`, async (route: Route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items: [] }) });
  });

  // Publish / unpublish (synchronous 200/204) — flip the mock lifecycle state
  // so the subsequent card + search refetch reflects the new share status.
  await page.route(
    `**/api/v1/entities/${SHARED_ENTITY_ID}/publish`,
    async (route: Route) => {
      const method = route.request().method();
      if (method === "POST") {
        state.sharedStatus = "shared";
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ resource: "entities", scope: "shared" }),
        });
        return;
      }
      if (method === "DELETE") {
        state.sharedStatus = "personal";
        await route.fulfill({ status: 204, body: "" });
        return;
      }
      await route.continue();
    },
  );

  // Entity read (exact id, no trailing segment) — state-dependent card. Declared
  // after /connections so the more specific glob keeps its own handler.
  await page.route(`**/api/v1/kg/entities/${SHARED_ENTITY_ID}`, async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(entityCard(SHARED_ENTITY_ID, SHARED_ENTITY_NAME, state.sharedStatus)),
    });
  });
}

test.describe("LUM-581 household entity sharing (/search)", () => {
  test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

  test("owner shares an entity: confirm → badge → filter → unshare reverts", async ({
    page,
  }) => {
    const state: ShareMockState = { sharedStatus: "personal" };
    await mockEntityShareRoutes(page, state);
    await loginWithSmokeCredentials(page);

    const entityButton = () =>
      page.getByRole("link", { name: new RegExp(`^${SHARED_ENTITY_NAME}`) });
    const filter = () => page.getByRole("checkbox", { name: "Shared with household" });
    const sharedBadge = () => entityButton().getByLabel("Shared with household");

    // Search: entity column lists the target as "Personal" (no shared badge).
    await page.goto("/search");
    await page.getByLabel("Search query").fill(QUERY);
    await expect(entityButton()).toBeVisible({ timeout: 15_000 });
    await expect(sharedBadge()).toHaveCount(0);

    // Filter before sharing: nothing shared yet → empty-shared message.
    await filter().check();
    await expect(page.getByText("No shared entries.")).toBeVisible();
    await filter().uncheck();

    // Open the entry page: owner sees the interactive toggle, unchecked + "Personal".
    await entityButton().click();
    const toggle = page.getByTestId("entity-share-toggle");
    const shareSwitch = toggle.getByRole("switch");
    await expect(shareSwitch).not.toBeChecked();
    await expect(toggle).toContainText("Personal");

    // Share: confirm in the dialog → flips to "Shared" + household hint.
    await shareSwitch.click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Share", exact: true }).click();
    await expect(shareSwitch).toBeChecked({ timeout: 15_000 });
    await expect(toggle).toContainText("Shared");
    await expect(page.getByText("Everyone in your household can find this.")).toBeVisible();

    // Back on the search, the row reads "Shared"; the filter keeps only the shared entity.
    await page.goBack();
    await expect(sharedBadge()).toBeVisible({ timeout: 15_000 });
    await filter().check();
    await expect(entityButton()).toBeVisible();
    await expect(page.getByRole("link", { name: new RegExp(OTHER_ENTITY_NAME) })).toHaveCount(0);
    await filter().uncheck();

    // Unshare: switch is checked (no confirm on unshare) → reverts to "Personal".
    await entityButton().click();
    const toggleAfter = page.getByTestId("entity-share-toggle");
    const switchAfter = toggleAfter.getByRole("switch");
    await expect(switchAfter).toBeChecked({ timeout: 15_000 });
    await switchAfter.click();
    await expect(switchAfter).not.toBeChecked({ timeout: 15_000 });
    await expect(toggleAfter).toContainText("Personal");
    await expect(page.getByText("Everyone in your household can find this.")).toHaveCount(0);

    // List reverts: the shared badge is gone again.
    await page.goBack();
    await expect(sharedBadge()).toHaveCount(0, { timeout: 15_000 });
  });
});
