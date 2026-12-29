// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1143 — the reminders page in a real browser at phone and desktop width: reached from the
// menu, the sections, a new reminder through the short form, snoozing a due one.
//
// `/api/v1/me/reminders` is MOCKED. When a reminder rings, what a repeat means and what the
// server refuses are Core's: `orchestrator/tests/test_schedule_times.py`,
// `test_reminders_routes.py`, `test_reminder_sweep.py` and
// `integration/test_reminders_live.py`. This spec asserts only what the page shows for the
// fields Core sends and which request it makes.
//
// Needs a signed-in stack like the other page specs (skipped without smoke credentials).

import { expect, test, type Page } from "@playwright/test";

import { expectNoPageHorizontalOverflow } from "./layout";
import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

function reminder(over: Record<string, unknown>): Record<string, unknown> {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    text: "Call the plumber",
    date: "2027-01-01",
    time: "09:00",
    repeat: "none",
    every: 1,
    weekdays: [],
    timezone: "Australia/Brisbane",
    state: "coming_up",
    when: "Friday 1 January, 9:00 am, once",
    rings_at: "2026-12-31T23:00:00Z",
    due_at: null,
    snoozed_until: null,
    ...over,
  };
}

const LIST = {
  due: [reminder({ id: "d", text: "Take the medicine", state: "due", when: "Wednesday 30 December, 9:00 am", rings_at: null })],
  coming_up: [reminder({})],
  paused: [reminder({ id: "p", text: "Put the bins out", state: "paused", when: "every Monday at 6:00 pm, next on Monday 4 January" })],
  can_ring: false,
};

async function mockReminders(page: Page, writes: string[]): Promise<void> {
  await page.route("**/api/v1/me/reminders**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1/me/reminders", "");
    if (request.method() === "GET") return route.fulfill({ status: 200, json: LIST });
    writes.push(`${request.method()} ${path}`);
    return route.fulfill({ status: path === "" ? 201 : 200, json: reminder({}) });
  });
}

for (const viewport of VIEWPORTS) {
  test.describe(`reminders page at ${viewport.label}`, () => {
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);
    test.use({ viewport: viewport.size });

    test("sections, a new reminder and a snooze", async ({ page }) => {
      const writes: string[] = [];
      await mockReminders(page, writes);
      await loginWithSmokeCredentials(page);
      await page.goto("/reminders");
      await expect(page.getByRole("heading", { level: 1, name: "Reminders" })).toBeVisible();
      for (const name of ["Due", "Coming up", "Paused"]) {
        await expect(page.getByRole("region", { name })).toBeVisible();
      }
      await expect(page.getByRole("link", { name: "Turn on notifications" })).toBeVisible();

      await page.getByRole("button", { name: "New reminder" }).click();
      await page.getByLabel("What").fill("Water the plants");
      await expectNoPageHorizontalOverflow(page);
      await page.getByRole("button", { name: "Set reminder" }).click();
      await expect(page.getByLabel("What")).toHaveCount(0);

      await page.getByRole("button", { name: "Snooze" }).click();
      await page.getByRole("menuitem", { name: "1 hour" }).click();
      await expect.poll(() => writes).toEqual(["POST ", "POST /d/snooze"]);
    });
  });
}
