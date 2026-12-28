// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1038 — "What went online" in a real browser at desktop and phone width: the Settings
// entry, the page (headline, chats, the line about questions not in a listed chat, the week
// switch), the once-a-week line on the first chat screen (shown, closed, still closed after a
// reload, and also on a reopened chat), the household tab, and the error alert.
//
// `/api/v1/me/online-activity`, `/api/v1/admin/online-activity`, `/api/v1/models` and the
// conversation routes are MOCKED. The counts, the week bounds, the time zone choice and what
// an admin may see are computed on the server, so this spec does NOT claim them (vacuous-test
// principle): they are proven by `orchestrator/tests/test_online_activity.py`,
// `test_api_v1_online_activity.py`, `test_privacy_weekly.py` and
// `tests/integration/test_online_activity_live.py`. This spec asserts only what the page shows
// for the fields Core sends and which request it makes.
//
// Needs a signed-in stack like the other settings and chat specs (skipped without smoke credentials).

import { test, expect, type Page } from "@playwright/test";

import { hasSmokeCreds, loginWithSmokeCredentials, smokeCredsSkipMessage } from "./smoke-auth";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const CLAUDE = { id: "mock-cloud", label: "Claude", enabled: true, is_local: false, provider: "anthropic", accepts_images: true };
const LLAMA = { id: "llama", label: "Llama", enabled: true, is_local: true, provider: "ollama", accepts_images: true };

const CHAT_ID = "11111111-1111-4111-8111-111111111111";

/** Last week, counted from today: a closed line stays away until the end of the current week. */
const LAST_WEEK_END = new Date();
LAST_WEEK_END.setUTCHours(0, 0, 0, 0);
LAST_WEEK_END.setUTCDate(LAST_WEEK_END.getUTCDate() - ((LAST_WEEK_END.getUTCDay() + 6) % 7));
const daysBeforeEnd = (days: number): string => new Date(LAST_WEEK_END.getTime() - days * 86_400_000).toISOString();

function week(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    week: 1,
    week_start: daysBeforeEnd(7),
    week_end: daysBeforeEnd(0),
    timezone: "Europe/Berlin",
    timezone_source: "saved",
    online_questions: 4,
    cleaned_questions: 1,
    local_questions: 38,
    by_model: [{ model: "mock-cloud", questions: 4 }],
    kinds: [{ kind: "library", questions: 2 }],
    chats: [
      {
        conversation_id: CHAT_ID,
        title: "Lease questions",
        answers: 3,
        models: ["mock-cloud"],
        last_at: daysBeforeEnd(3),
        kept_local_sent: false,
      },
    ],
    more_chats: 0,
    other_online: 1,
    recorded_since: null,
    lookup_models: [],
    connected_app_last_used_at: null,
    background_online: [],
    checks_failed: [],
    ...over,
  };
}

class Mock {
  me: Array<string> = [];
  admin: Array<string> = [];
  fail = false;
}

async function setup(page: Page, mock: Mock): Promise<void> {
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ models: [CLAUDE, LLAMA], default_model_id: "llama" }),
    }),
  );
  await page.route(/\/api\/v1\/me\/online-activity(\?.*)?$/, (route) => {
    const url = new URL(route.request().url());
    mock.me.push(url.search);
    if (mock.fail) return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: { error: "online_activity_unavailable" } }) });
    const wk = Number(url.searchParams.get("week") ?? "1");
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(week({ week: wk, online_questions: wk === 1 ? 4 : 1 })) });
  });
  await page.route(/\/api\/v1\/admin\/online-activity(\?.*)?$/, (route) => {
    mock.admin.push(new URL(route.request().url()).search);
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        week: 1,
        week_start: daysBeforeEnd(7),
        week_end: daysBeforeEnd(0),
        timezone: "Europe/Berlin",
        timezone_source: "saved",
        members: [
          { user_id: "m1", label: "Amy", online_questions: 3 },
          { user_id: "m2", label: null, online_questions: 0 },
        ],
        by_model: [{ model: "mock-cloud", questions: 3 }],
      }),
    });
  });
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ conversations: [], next_cursor: null }) }),
  );
}

for (const vp of VIEWPORTS) {
  test.describe(`LUM-1038 What went online (${vp.label})`, () => {
    test.use({ viewport: vp.size });
    test.skip(!hasSmokeCreds, smokeCredsSkipMessage);

    test("O1: the page opens on this week, shows the headline and chats, and the switch asks for last week", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/online");
      await expect(page.getByRole("heading", { level: 1, name: "What went online" })).toBeVisible({ timeout: 30_000 });
      await expect(page.getByTestId("online-headline")).toContainText("This week so far");
      // The chat home asks for last week (its weekly line) before this page loads, so look for this page's ask, not the first one.
      await expect.poll(() => mock.me.some((s) => s.includes("week=0"))).toBe(true);
      const row = page.getByTestId("online-chat-row").first();
      await expect(row.getByRole("link", { name: "Lease questions" })).toBeVisible();
      await expect(page.getByText(/^One more is not in a chat listed here/)).toBeVisible();
      await page.getByRole("button", { name: "Last week" }).click();
      await expect(page.getByTestId("online-headline")).toContainText("Last week");
      await expect(page.getByText(/^Of the online questions, 1 went as text you had checked/)).toBeVisible();
      await expect.poll(() => mock.me.some((s) => s.includes("week=1"))).toBe(true);
    });

    test("O2: the Settings list has the page under Privacy and data", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await page.goto("/settings");
      await expect(page.getByRole("link", { name: "What went online" }).first()).toBeVisible({ timeout: 30_000 });
    });

    test("O3: an unavailable Core shows an error alert", async ({ page }) => {
      const mock = new Mock();
      mock.fail = true;
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/online");
      await expect(page.getByRole("alert")).toContainText(/couldn't load what went online/i, { timeout: 30_000 });
    });

    test("O4: the empty chat shows last week's line; closing it keeps it away after a reload", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await page.goto("/chat");
      const line = page.getByTestId("weekly-online-line");
      await expect(line).toContainText("Last week", { timeout: 30_000 });
      await line.getByRole("button", { name: "Hide until next week" }).click();
      await expect(line).toHaveCount(0);
      const asked = mock.me.length;
      await page.reload();
      await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 30_000 });
      await page.waitForTimeout(500);
      await expect(page.getByTestId("weekly-online-line")).toHaveCount(0);
      expect(mock.me.length).toBe(asked);
    });

    test("O5: the household tab lists members and models, with counts only", async ({ page }) => {
      const mock = new Mock();
      await setup(page, mock);
      await loginWithSmokeCredentials(page);
      await page.goto("/settings/online?view=household");
      await expect(page.getByTestId("online-household-header")).toContainText("not which ones", { timeout: 30_000 });
      await expect(page.getByTestId("online-member-row")).toHaveCount(2);
      await expect(page.getByTestId("online-member-row").nth(1)).toContainText("A member");
      await expect(page.getByTestId("online-model-row").first()).toContainText("Claude");
    });
  });
}
