// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1184 — the map of everything Lumogis knows. Desktop and phone.
//
// Every /api call is answered by `page.route`, sign-in included, so this needs only the
// built web app (PLAYWRIGHT_BASE_URL), no stack and no credentials.
//
// What this spec does NOT prove, on purpose (vacuous-test principle): which entries and
// items a member may see, and which saved places are whose. The server computes those;
// they are proven against real Postgres in the orchestrator's integration tests. The
// mocks here only drive the flow: open, search, choose, walk on, back, the way between
// two, the list, the keyboard, and that a second visit saves nothing and looks the same.

import AxeBuilder from "@axe-core/playwright";
import { test, expect, type Page, type Route } from "@playwright/test";

import { pageOverflowPx } from "./layout";

const ENTRIES = [
  { id: "anna", name: "Anna", kind: "person" },
  { id: "ben", name: "Ben", kind: "person" },
  { id: "club", name: "Rowing club", kind: "org" },
  { id: "garden", name: "Garden", kind: "project" },
] as const;

const ITEMS = [
  { kind: "document", ref_id: "7", title: "Season plan", entries: [0, 1] },
  { kind: "note", ref_id: "n1", title: "Boat repairs", entries: [1, 2] },
  { kind: "chat", ref_id: "c1", title: "Seeds to order", entries: [0, 3] },
  { kind: "chat", ref_id: "c2", title: "Regatta weekend", entries: [0, 1] },
] as const;

const READ_AT = "2026-10-01T10:00:00Z";

interface Saved {
  replace: boolean;
  places: Array<{ id: string; x: number; y: number }>;
}

/** A signed-in member with the small map above. Saved places come back on the next read. */
async function mockApi(
  page: Page,
  saved: Record<string, { x: number; y: number }> = {},
  entries: ReadonlyArray<{ id: string; name: string; kind: string }> = ENTRIES,
): Promise<Saved[]> {
  const puts: Saved[] = [];
  const places = new Map<string, { x: number; y: number }>(Object.entries(saved));
  const user = { id: "u1", email: "anna@example.com", role: "user", display_name: "Anna" };
  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === "/api/v1/setup/status") return json(route, { needs_setup: false });
      if (path === "/api/v1/auth/me") return json(route, user);
      if (path === "/api/v1/auth/refresh") return json(route, { access_token: "t", user });
      if (path === "/api/v1/me/shell") {
        return json(route, {
          email_connected: false,
          can_act: false,
          pending_approvals: 0,
          knowledge_graph_on: false,
          account_label: "Anna",
        });
      }
      if (path === "/api/v1/me/onboarding") {
        return json(route, { completed_at: READ_AT });
      }
      if (path === "/api/v1/kg/map") {
        return json(route, {
          entries: entries.map((e) => ({ ...e, aliases: [], x: places.get(e.id)?.x ?? null, y: places.get(e.id)?.y ?? null })),
          items: ITEMS.map((i) => ({ ...i, read_at: READ_AT })),
          entries_total: entries.length,
          items_total: ITEMS.length,
        });
      }
      if (path === "/api/v1/kg/new") {
        return json(route, {
          total: 1,
          counts: { person: 1, org: 0, project: 0, concept: 0, other: 0 },
          entries: [
            { id: "anna", name: "Anna", kind: "person", items: 3, source_kind: "document", source_title: "Season plan", found_at: READ_AT },
          ],
          appears_with: [{ id: "ben", name: "Ben" }],
        });
      }
      if (path === "/api/v1/kg/map/places" && request.method() === "PUT") {
        const body = request.postDataJSON() as Saved;
        puts.push(body);
        for (const p of body.places) places.set(p.id, { x: p.x, y: p.y });
        return route.fulfill({ status: 204 });
      }
      if (path === "/api/v1/kg/entities/anna") {
        return json(route, {
          entity_id: "anna",
          name: "Anna",
          type: "PERSON",
          aliases: [],
          summary: null,
          sources: [],
          scope: "personal",
          owner_user_id: "u1",
          is_owner: true,
          version: 1,
        });
      }
      if (path === "/api/v1/kg/entities/anna/mentions") {
        return json(route, { mentions: [], counts: { document: 0, chat: 0, ai_tool: 0 }, total: 0 });
      }
      if (path === "/api/v1/kg/entities/anna/connections") {
        const row = (entity_id: string, name: string, document: number, chat: number) => ({
          entity_id,
          name,
          kind: "person",
          shared: { document, chat, note: 0 },
          last_shared_at: READ_AT,
          examples: [],
        });
        return json(route, { connections: [row("ben", "Ben", 1, 1), row("garden", "Garden", 0, 1)], total: 2, truncated: false });
      }
      return json(route, { detail: "not mocked" }, 404);
    },
  );
  return puts;
}

const panel = (page: Page) => page.getByTestId("map-panel");
const heading = (page: Page, name: string) => panel(page).getByRole("heading", { level: 2, name });

async function openMap(page: Page, address = "/map"): Promise<void> {
  await page.goto(address);
  await expect(page.getByTestId("map-canvas")).toBeVisible({ timeout: 20_000 });
}

async function search(page: Page, text: string): Promise<void> {
  const box = page.getByRole("combobox", { name: "Find on the map" });
  await box.fill(text);
  await box.press("Enter");
}

/** Anna in the middle with Ben to the east, so the arrow to the right has one answer. */
const CROSS = { anna: { x: 0, y: 0 }, ben: { x: 300, y: 0 }, club: { x: 0, y: 300 }, garden: { x: -300, y: 0 } };

/** Where an entry is on the screen: the mouse is moved over the canvas until its tip shows. */
async function findOnCanvas(page: Page, tip: string): Promise<{ x: number; y: number }> {
  const box = (await page.getByTestId("map-canvas").boundingBox())!;
  for (let y = box.y + 12; y < box.y + box.height; y += 22) {
    for (let x = box.x + 12; x < box.x + box.width; x += 22) {
      await page.mouse.move(x, y);
      await page.evaluate(() => new Promise(requestAnimationFrame));
      if (await page.getByText(tip, { exact: true }).isVisible()) return { x, y };
    }
  }
  throw new Error(`no entry on the canvas says "${tip}"`);
}

async function seriousViolations(page: Page): Promise<string[]> {
  const result = await new AxeBuilder({ page }).include("#lumogis-main").withTags(["wcag2a", "wcag2aa"]).analyze();
  return result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => v.id);
}

for (const [device, viewport] of [
  ["desktop", { width: 1440, height: 900 }],
  ["phone", { width: 390, height: 844 }],
] as const) {
  test.describe(`map, ${device}`, () => {
    test.use({ viewport, hasTouch: device === "phone", contextOptions: { reducedMotion: "reduce" } });

    test("choose, read why, walk on, go back, show the way, list", async ({ page }) => {
      await mockApi(page);
      await openMap(page);
      await search(page, "anna");
      await expect(heading(page, "Anna")).toBeVisible();

      // The same companions, with the same reasons, as the entry page's Connections.
      const onMap = panel(page).getByTestId("map-companion");
      await expect(onMap).toHaveCount(2);
      const reasons = await onMap.allInnerTexts();
      await panel(page).getByRole("link", { name: "Open entry" }).click();
      const rows = page.getByTestId("connection-row");
      await expect(rows).toHaveCount(2);
      for (const [i, row] of (await rows.allInnerTexts()).entries()) {
        const why = row.split("\n")[1]!.trim();
        expect(reasons[i]).toContain(why);
      }
      await page.getByRole("link", { name: "Show on the map" }).click();
      await expect(heading(page, "Anna")).toBeVisible();

      await onMap.first().getByRole("button", { name: "Ben", exact: true }).click();
      await expect(heading(page, "Ben")).toBeVisible();
      await page.goBack();
      await expect(heading(page, "Anna")).toBeVisible();

      await panel(page).getByRole("button", { name: "Show the way to …" }).click();
      const way = panel(page).getByRole("combobox", { name: "Show the way to" });
      await way.fill("rowing");
      await way.press("Enter");
      await expect(panel(page).getByTestId("map-hop")).toHaveCount(2);
      expect(await seriousViolations(page)).toEqual([]);

      await page.getByRole("button", { name: "List", exact: true }).click();
      await page.getByTestId("map-list").getByRole("button", { name: /^Garden / }).click();
      await expect(heading(page, "Garden")).toBeVisible();
      expect(await pageOverflowPx(page)).toBeLessThanOrEqual(0);
    });

    test("the highlight on Today opens that entry on the map", async ({ page }) => {
      await mockApi(page);
      await page.goto("/today");
      const highlight = page.getByTestId("new-highlight");
      await expect(highlight).toContainText("First found in the document “Season plan”", { timeout: 20_000 });
      expect(await pageOverflowPx(page)).toBeLessThanOrEqual(0);
      expect(await seriousViolations(page)).toEqual([]);
      await highlight.getByRole("link", { name: "Anna", exact: true }).click();
      await expect(heading(page, "Anna")).toBeVisible();
    });

    test("on the canvas: drag without choosing, tap an entry, step with an arrow key", async ({ page }) => {
      await mockApi(page, CROSS);
      await openMap(page);
      await page.evaluate(() => document.fonts.ready);
      const anna = await findOnCanvas(page, "Anna: in 3 items");

      // A drag that starts on an entry moves the map and chooses nothing.
      await page.mouse.down();
      await page.mouse.move(anna.x - 60, anna.y + 40, { steps: 4 });
      await page.mouse.up();
      await expect(heading(page, "4 entries")).toBeVisible();

      // The entry moved with the map.
      if (device === "phone") await page.touchscreen.tap(anna.x - 60, anna.y + 40);
      else await page.mouse.click(anna.x - 60, anna.y + 40);
      await expect(heading(page, "Anna")).toBeVisible();

      await page.getByTestId("map-canvas").focus();
      await page.keyboard.press("ArrowRight");
      await expect(heading(page, "Ben")).toBeVisible();
    });

    test("keyboard only", async ({ page }) => {
      await mockApi(page);
      await openMap(page);
      await page.getByRole("combobox", { name: "Find on the map" }).focus();
      await page.keyboard.type("ben");
      await page.keyboard.press("Enter");
      await expect(heading(page, "Ben")).toBeVisible();
      await panel(page).getByTestId("map-companion").first().getByRole("button", { name: "Anna", exact: true }).focus();
      await page.keyboard.press("Enter");
      await expect(heading(page, "Anna")).toBeVisible();
      await page.getByTestId("map-canvas").focus();
      await page.keyboard.press("+");
      await page.keyboard.press("Escape");
      await expect(heading(page, "Anna")).toBeHidden();
    });

    // The panel lies over the map and the list only on a phone. Declared there only, not skipped
    // elsewhere: the CI lane fails on a skip that is not on its allowlist.
    if (device === "phone") {
      test("choosing with the panel low keeps the entry above the raised panel", async ({ page }) => {
        // Both of Anna's companions far above her, so she is framed at the foot of the map.
        await mockApi(page, { anna: { x: 0, y: 600 }, ben: { x: -100, y: 0 }, garden: { x: 100, y: 0 }, club: { x: 300, y: 0 } });
        await openMap(page);
        await page.evaluate(() => document.fonts.ready);
        const canvas = page.getByTestId("map-canvas");
        const height = () => canvas.evaluate((el) => el.clientHeight);
        const heightBefore = await height();
        const sheet = page.getByRole("complementary", { name: "Details" });
        const grab = page.getByRole("button", { name: "Make this panel larger or smaller" });
        const lower = async () => {
          await grab.click();
          await grab.click();
        };
        await lower();
        await search(page, "anna");
        await expect(heading(page, "Anna")).toBeVisible();
        // The bottom bar is away while the search box has focus.
        await page.getByRole("combobox", { name: "Find on the map" }).blur();
        await expect.poll(height).toBe(heightBefore);
        const raisedTop = (await sheet.boundingBox())!.y;
        // Out of the way to look for her: moving the panel by hand does not move the map.
        await lower();
        const anna = await findOnCanvas(page, "Anna: in 3 items");
        expect(anna.y).toBeLessThan(raisedTop);
      });

      test("the end of the list lies above the panel", async ({ page }) => {
        const more = Array.from({ length: 40 }, (_, i) => ({ id: `m${i}`, name: `Member ${i}`, kind: "person" }));
        await mockApi(page, {}, [...ENTRIES, ...more]);
        await openMap(page);
        await page.getByRole("button", { name: "List", exact: true }).click();
        const list = page.getByTestId("map-list");
        const scrolled = await list.evaluate((el) => {
          const box = el.parentElement!;
          box.scrollTop = box.scrollHeight;
          return box.scrollTop;
        });
        expect(scrolled).toBeGreaterThan(0);
        const last = (await list.getByRole("button").last().boundingBox())!;
        const sheet = (await page.getByRole("complementary", { name: "Details" }).boundingBox())!;
        expect(last.y + last.height).toBeLessThanOrEqual(sheet.y);
      });
    }

    test("the second visit saves nothing and looks the same", async ({ page }) => {
      const puts = await mockApi(page);
      await openMap(page);
      await expect.poll(() => puts.length).toBe(1);
      expect(puts[0]!.replace).toBe(false);
      expect(puts[0]!.places).toHaveLength(ENTRIES.length);
      await page.evaluate(() => document.fonts.ready);
      const canvas = page.getByTestId("map-canvas");
      // The drawing itself: a screenshot also has the frame's corner, whose smoothing varies by a pixel.
      const picture = () => canvas.evaluate((el) => (el as HTMLCanvasElement).toDataURL());
      const before = await picture();

      await page.reload();
      await expect(canvas).toBeVisible();
      await expect.poll(async () => (await picture()) === before).toBe(true);
      expect(puts).toHaveLength(1);
      expect(await pageOverflowPx(page)).toBeLessThanOrEqual(0);
      expect(await seriousViolations(page)).toEqual([]);
    });

    test("a notice above the page does not push the map off the screen", async ({ page, context }) => {
      await mockApi(page);
      await openMap(page);
      const main = page.locator("#lumogis-main");
      const heightBefore = await page.getByTestId("map-page").evaluate((el) => el.clientHeight);
      await context.setOffline(true);
      await expect.poll(() => page.getByTestId("map-page").evaluate((el) => el.clientHeight)).toBeLessThan(heightBefore);
      expect(await main.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    });

    test("on a very low screen a notice scrolls away instead of squeezing the page", async ({ page, context }) => {
      await mockApi(page);
      await page.setViewportSize({ width: 390, height: 430 });
      await openMap(page);
      await context.setOffline(true);
      const main = page.locator("#lumogis-main");
      await expect.poll(() => main.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeGreaterThan(1);
      const share = await page.getByTestId("page-full").evaluate((el) => el.lastElementChild!.clientHeight / el.clientHeight);
      expect(share).toBeGreaterThan(0.95);
    });
  });
}
