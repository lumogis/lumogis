// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1198 — shared lists in a real browser, at desktop and phone width: the menu item opens
// the page (on a phone it sits under More), an item is added and ticked, ticked items wait in a
// closed part, and the page fits the screen.
//
// Hybrid: smoke login on a live stack + `page.route` mocks for `/api/v1/lists` and the
// `lists_available` flag of `/api/v1/me/shell`, so no Home Assistant is needed. What Home
// Assistant holds and what Core refuses is proved by orchestrator/tests/test_house_lists.py,
// test_api_v1_lists.py and the live test against the test house.

import { expect, test, type Page } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 }, phone: false },
  { label: "390", size: { width: 390, height: 844 }, phone: true },
] as const;

interface Item {
  uid: string;
  text: string;
  done: boolean;
}

async function mockLists(page: Page): Promise<void> {
  const items: Item[] = [{ uid: "1", text: "Bread", done: false }];
  const ok = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/v1/me/shell", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), lists_available: true } });
  });
  await page.route("**/api/v1/lists", (route) =>
    route.fulfill(
      ok({
        lists: [
          { id: "todo.shopping_list", name: "Shopping list", can_add: true, can_tick: true, readable: true, items, more: 0 },
        ],
      }),
    ),
  );
  await page.route("**/api/v1/lists/*/items", (route) => {
    const body = route.request().postDataJSON() as { text?: string; uid?: string; done?: boolean };
    if (route.request().method() === "POST") {
      items.push({ uid: String(items.length + 1), text: body.text!, done: false });
      return route.fulfill(ok({ result: "added" }));
    }
    items.find((i) => i.uid === body.uid)!.done = body.done!;
    return route.fulfill(ok({ result: "ok" }));
  });
}

for (const viewport of VIEWPORTS) {
  test.describe(`shared lists at ${viewport.label}`, () => {
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.use({ viewport: viewport.size, hasTouch: viewport.phone });

    test("open from the menu, add an item and tick it", async ({ page }) => {
      await mockLists(page);
      await loginWithSmokeCredentials(page);

      if (viewport.phone) await page.getByRole("button", { name: "More" }).click();
      await page.getByRole("link", { name: "Lists" }).click();
      await expect(page).toHaveURL(/\/lists$/);
      await expect(page.getByRole("heading", { level: 1, name: "Lists" })).toBeVisible();

      const box = page.getByRole("textbox", { name: "Add to Shopping list" });
      await box.fill("Milk");
      await box.press("Enter");
      await expect(box).toHaveValue("");
      await expect(page.getByRole("checkbox", { name: "Milk" })).not.toBeChecked();

      await page.getByRole("checkbox", { name: "Milk" }).click();
      const ticked = page.getByRole("button", { name: "Ticked (1)" });
      await expect(ticked).toBeVisible();
      await expect(page.getByRole("checkbox", { name: "Milk" })).toHaveCount(0);
      await ticked.click();
      await expect(page.getByRole("checkbox", { name: "Milk" })).toBeChecked();

      await expectNoPageHorizontalOverflow(page);
    });
  });
}
