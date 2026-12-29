// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// A search asked for in chat, in the built extension with the panel closed: the alarm wakes the
// background worker, which takes the search from the stand-in for Core, runs it in its own window
// and sends the offers back. The test build rings every 3 seconds instead of 30.

import { expect, test, type Page } from "@playwright/test";

import { startWorld, type World } from "./world";

const ID = "0b9f6f0e-0000-4000-8000-000000001211";

let world: World;
let panel: Page;

test.beforeAll(async () => {
  world = await startWorld();
  panel = await world.panel();
});
test.afterAll(async () => world.close());

/** Connects, says which warnings were seen, switches searches from chat on and closes the panel. */
test.beforeEach(async () => {
  if (panel.isClosed()) panel = await world.panel();
  await world.reset(panel);
  await panel.getByLabel("Connection code").fill(world.code);
  await panel.getByRole("button", { name: "Connect" }).click();
  await panel.evaluate(() => chrome.storage.local.set({ told: ["www.facebook.com"] }));
  await panel.getByRole("switch", { name: "Start searches from chat" }).click();
  await expect.poll(() => panel.evaluate(async () => !!(await chrome.alarms.get("fromChat")))).toBe(true);
  // Something else stays open, as in a member's browser.
  await world.context.newPage();
  await panel.close();
});

const calls = (end: string) => world.asked.filter((a) => a.path.endsWith(end)).map((a) => JSON.parse(a.body));
const resultSent = async () => {
  await expect.poll(() => calls("/result").length, { timeout: 60_000 }).toBe(1);
  return calls("/result")[0];
};
const sitePages = () => world.context.pages().filter((p) => p.url().startsWith("https://www.facebook.com/"));
const wanted = { id: ID, site: "facebook", words: "bike", max_price: 100 };

test("takes the search, reads the offers in its own window and sends them once", async () => {
  world.core.waiting = wanted;
  const result = await resultSent();
  expect(calls("/take")[0]).toEqual({ sites: ["facebook"], busy: false });
  expect(result).toMatchObject({ ending: "done", left_out: {} });
  expect(result.offers.map((o: { price: number }) => o.price)).toEqual([10, 30, 40]);
  expect(result.offers[0]).toMatchObject({ title: "Red city bike", links: ["https://www.facebook.com/marketplace/item/1"] });
  expect(world.hits.map((h) => h.url)).toEqual([
    "/marketplace/search/?query=bike&maxPrice=100",
    "/marketplace/item/1",
    "/marketplace/item/3",
    "/marketplace/item/4",
  ]);
  await expect.poll(() => sitePages().length).toBe(0);
});

test("stops when home says so", async () => {
  world.core.delayMs = 6000;
  world.core.goOn = false;
  world.core.waiting = wanted;
  const result = await resultSent();
  expect(result.ending).toBe("stopped");
  expect(result.offers.length).toBeLessThan(3);
  expect(calls("/alive")[0]).toEqual({ done: 1, total: 3 });
  await expect.poll(() => sitePages().length).toBe(0);
});

test("stops when the member switches it off", async () => {
  world.core.delayMs = 6000;
  world.core.waiting = wanted;
  await expect.poll(() => calls("/read-offer").length, { timeout: 30_000 }).toBe(1);
  const again = await world.panel();
  await again.getByRole("switch", { name: "Start searches from chat" }).click();
  expect((await resultSent()).ending).toBe("stopped");
});

test("leaves the window open on a robot check", async () => {
  world.use({
    page: (url) =>
      url.pathname === "/marketplace/item/3"
        ? { status: 200, body: `<h1>Wait</h1><iframe src="https://www.google.com/recaptcha/api2/anchor" width="304" height="78"></iframe>` }
        : undefined,
  });
  world.core.waiting = wanted;
  expect((await resultSent()).ending).toBe("robot_check");
  expect(sitePages().map((p) => p.url())).toEqual(["https://www.facebook.com/marketplace/item/3"]);
});
