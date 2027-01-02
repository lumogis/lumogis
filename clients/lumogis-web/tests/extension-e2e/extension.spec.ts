// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The built extension, as a member uses it, against the invented marketplace (world.ts). This
// also proves that the functions handed to executeScript still stand alone after the build.

import { expect, test, type Page } from "@playwright/test";

import { startWorld, type World } from "./world";

let world: World;
let panel: Page;

test.beforeAll(async () => {
  world = await startWorld();
  panel = await world.panel();
});
test.afterAll(async () => world.close());
test.beforeEach(async () => {
  await world.reset(panel);
  await panel.getByLabel("Connection code").fill(world.code);
  await panel.getByRole("button", { name: "Connect" }).click();
  // The list of allowed sites is read after connecting.
  await expect(panel.getByRole("radio", { name: "market.test" })).toBeVisible();
});

async function search(site: string, more: { maxPrice?: string; distance?: string } = {}): Promise<void> {
  await panel.getByLabel("Search for").fill("bike");
  if (more.maxPrice) await panel.getByLabel(/Highest price/).fill(more.maxPrice);
  if (more.distance) await panel.getByLabel(/Distance in km/).fill(more.distance);
  await panel.getByRole("radio", { name: site, exact: true }).check();
  await panel.getByRole("button", { name: "Search", exact: true }).click();
  await panel.getByRole("button", { name: "Search here anyway" }).click();
}

const ended = async (sentence: RegExp | string): Promise<void> => {
  await expect(panel.getByRole("heading", { name: "Result" })).toBeVisible({ timeout: 60_000 });
  await expect(panel.getByText(sentence)).toBeVisible();
};
const offersOpened = (): string[] => world.hits.filter((h) => h.url.startsWith("/ad/")).map((h) => h.url);
/** Waits a moment and says whether the marketplace heard anything more. */
const quiet = async (): Promise<boolean> => {
  const before = world.hits.length;
  await panel.waitForTimeout(1500);
  return world.hits.length === before;
};

test("(a) (b) searches, filters, reads 12 offers and asks for nothing but pages and the search", async () => {
  await search("market.test", { maxPrice: "135", distance: "20" });
  await ended("Done.");
  await expect(panel.getByRole("heading", { name: "11 offers fit" })).toBeVisible();
  await panel.getByText("Left out (1)").click();
  await expect(panel.getByText("Already sold or reserved")).toBeVisible();
  // Both filters went through the page's own forms; the distance one left out number 4. The site
  // only offers 50 km where 20 was asked for, so the place counts as not checked.
  await expect(panel.getByText("The place isn't checked")).toHaveCount(11);
  expect(offersOpened()).toEqual([1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13].map((n) => `/ad/${n}`));
  expect(new Set(world.hits.map((h) => h.method))).toEqual(new Set(["GET"]));
  expect(world.hits.filter((h) => /message|buy|logout|basket/.test(h.url))).toEqual([]);
  expect(world.hits.slice(0, 2).map((h) => h.url)).toEqual(["/", "/search?q=bike"]);
  await expect(panel.getByRole("link", { name: "Open offer" }).first()).toHaveAttribute("href", "https://market.test/ad/1");
  // The price as written, without the struck-through one.
  await expect(panel.getByText("$999")).toHaveCount(0);
  expect(world.asked.filter((a) => a.body.includes("Footer words") || a.body.includes("Something else"))).toEqual([]);
});

test("(c) a robot check on the third offer ends the run, with no further request", async () => {
  world.use({
    page: (url) =>
      url.pathname === "/ad/3"
        ? { status: 200, body: `<h1>Wait</h1><iframe src="https://www.google.com/recaptcha/api2/anchor" width="304" height="78"></iframe>` }
        : undefined,
  });
  await search("market.test");
  await ended(/check that you're a person/);
  expect(offersOpened()).toEqual(["/ad/1", "/ad/2", "/ad/3"]);
  expect(await quiet()).toBe(true);
});

test("(d) a sign-in page ends the run", async () => {
  world.use({ page: (url) => (url.pathname === "/ad/1" ? { status: 200, body: `<form><input type="password"></form>` } : undefined) });
  await search("market.test");
  await ended(/asks you to sign in/);
  expect(offersOpened()).toEqual(["/ad/1"]);
});

test("(e) a redirect to another host ends the run, and its text never goes home", async () => {
  world.use({
    page: (url) => {
      if (url.pathname === "/ad/2") return { status: 302, headers: { Location: "https://other.test/secret" } };
      if (url.pathname === "/secret") return { status: 200, body: `<h1>SECRET-OTHER-HOST $5</h1>` };
      return undefined;
    },
  });
  await search("market.test");
  await ended("The tab left this site, so Lumogis stopped.");
  expect(world.asked.filter((a) => a.body.includes("SECRET"))).toEqual([]);
  expect(offersOpened()).toEqual(["/ad/1", "/ad/2"]);
});

test("(f) Stop ends it, and nothing more is requested", async () => {
  world.core.delayMs = 1000;
  await search("market.test");
  await expect(panel.getByText("Reading offer 2 of 12")).toBeVisible({ timeout: 30_000 });
  await panel.getByRole("button", { name: "Stop" }).click();
  await ended("Stopped.");
  expect(await quiet()).toBe(true);
});

test("(g) a revoked key ends the run, and the member disconnects", async () => {
  world.core.revoked = true;
  await search("market.test");
  await ended(/didn't accept this browser/);
  expect(world.hits).toEqual([]);
  expect(await panel.evaluate(() => chrome.storage.local.get("connection"))).toHaveProperty("connection");
  await panel.getByRole("button", { name: "Disconnect" }).click();
  await expect(panel.getByLabel("Connection code")).toBeVisible();
});

test("(h) a 429 without a body ends the run", async () => {
  world.use({ page: (url) => (url.pathname === "/ad/2" ? { status: 429 } : undefined) });
  await search("market.test");
  await ended(/site refused the page/);
  expect(offersOpened()).toEqual(["/ad/1", "/ad/2"]);
  expect(await quiet()).toBe(true);
});

test("(j) the Facebook recipe: its search address, its offers", async () => {
  await search("Facebook Marketplace", { maxPrice: "100" });
  await ended("Done.");
  await expect(panel.getByRole("heading", { name: "3 offers fit" })).toBeVisible();
  expect(world.hits.map((h) => h.url)).toEqual([
    "/marketplace/search/?query=bike&maxPrice=100",
    "/marketplace/item/1",
    "/marketplace/item/3",
    "/marketplace/item/4",
  ]);
});

test("(j) the eBay recipe: its search address, its offers", async () => {
  await panel.getByRole("radio", { name: "eBay" }).check();
  await panel.getByLabel("eBay website").selectOption("www.ebay.com.au");
  await search("eBay");
  await ended("Done.");
  expect(world.hits.map((h) => `${h.host}${h.url}`)).toEqual([
    "www.ebay.com.au/sch/i.html?_nkw=bike&LH_BIN=1",
    "www.ebay.com.au/itm/bike/1",
    "www.ebay.com.au/itm/bike/3",
  ]);
});

test("(i) the shipped build: without Chrome's permission it says so, and the question was asked", async () => {
  const shipped = await startWorld("dist-extension");
  try {
    const page = await shipped.panel();
    // Chrome's own question can't be pressed by a program: record it and answer "no".
    await page.evaluate(() => {
      const asked: unknown[] = [];
      Object.assign(window, { asked });
      chrome.permissions.request = (async (what: unknown) => {
        asked.push(what);
        return false;
      }) as typeof chrome.permissions.request;
    });
    await page.getByLabel("Connection code").fill(shipped.code);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByRole("alert")).toHaveText("Lumogis can only connect when Chrome allows the address of your home.");
    expect(await page.evaluate(() => (window as unknown as { asked: unknown[] }).asked)).toEqual([{ origins: ["http://127.0.0.1/*"] }]);
    expect(await page.evaluate(() => chrome.storage.local.get("connection"))).toEqual({});
    expect(await page.evaluate(() => chrome.runtime.getManifest().host_permissions ?? [])).toEqual([]);
    expect(shipped.asked).toEqual([]);
  } finally {
    await shipped.close();
  }
});
