// @vitest-environment node
// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The run: its limits and every way it ends. Time is faked; the browser is fakeSite.ts.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { HomeError } from "../../extension/src/home";
import { scroll } from "../../extension/src/page/scroll";
import { runSearch, type RunResult } from "../../extension/src/run";
import type { Wish } from "../../extension/src/wish";
import { cards, fakeBrowser, fields, HOST, type FakePage } from "./fakeSite";

const wish: Wish = { words: "bike", maxPrice: null, distanceKm: null, must: "" };
const ad = (n: number) => `https://${HOST}/ad/${n}`;
type Browser = ReturnType<typeof fakeBrowser>;

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

function start(browser: Browser, controller = new AbortController(), site = HOST) {
  return runSearch({ wish, site, signal: controller.signal, deps: browser.deps });
}

async function finish(run: Promise<RunResult>): Promise<RunResult> {
  await vi.runAllTimersAsync();
  return run;
}

const offerPages = (browser: Browser) => browser.opened.filter((o) => o.address.includes("/ad/")).map((o) => o.address);

describe("a whole run", () => {
  it("searches, opens at most 12 of 40 offers, at least 5 seconds apart, and sorts them", async () => {
    const browser = fakeBrowser({}, { results: cards(40) });
    const result = await finish(start(browser));
    expect(result.ending).toBe("done");
    expect(offerPages(browser)).toHaveLength(12);
    expect(result.offers.map((o) => o.price)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
    const gaps = browser.opened.slice(1).map((o, i) => o.at - browser.opened[i].at);
    expect(Math.min(...gaps)).toBeGreaterThanOrEqual(5000);
    expect(browser.counts.get(HOST)).toBe(14);
  });

  it("does not take the front page's offers before the search has changed the page", async () => {
    const teaser = [{ address: ad(99), title: "Teaser", priceText: "$1" }];
    const browser = fakeBrowser({}, { front: teaser, results: cards(2) });
    await finish(start(browser));
    expect(offerPages(browser)).toEqual([ad(1), ad(2)]);
  });

  it("scrolls at most 3 times for more offers", async () => {
    const browser = fakeBrowser({}, { results: cards(2) });
    const run_ = browser.deps.scripting.run;
    let scrolls = 0;
    // A list that grows by one offer with every scroll.
    browser.deps.scripting.run = async (id, func, args) => {
      if (func === (scroll as unknown)) scrolls++;
      const value = await run_(id, func, args);
      const list = args[0] === "offers" && (value as unknown[]).length;
      return list ? cards(2 + scrolls) : value;
    };
    await finish(start(browser));
    expect(scrolls).toBe(3);
    expect(offerPages(browser)).toHaveLength(5);
  });

  it("opens a recipe's search address and never types there", async () => {
    const item = "https://www.facebook.com/marketplace/item/5";
    const browser = fakeBrowser(
      { "https://www.facebook.com/marketplace/search/?query=bike": { cards: [{ address: item, title: "Bike", priceText: "$5" }] } },
      { host: "www.facebook.com" },
    );
    const result = await finish(start(browser, new AbortController(), "www.facebook.com"));
    expect(result.ending).toBe("done");
    expect(browser.fill).not.toHaveBeenCalled();
    expect(browser.opened.map((o) => o.address)).toEqual(["https://www.facebook.com/marketplace/search/?query=bike", item]);
  });

  it("opens no address a page names that fails the check", async () => {
    const evil = ["https://evil.test/ad/1", `https://${HOST}/ad/logout`, "javascript:alert(1)"];
    const browser = fakeBrowser({}, { results: [...evil.map((address) => ({ address, title: "x", priceText: "$1" })), ...cards(1)] });
    await finish(start(browser));
    expect(offerPages(browser)).toEqual([ad(1)]);
  });
});

describe("a run ends", () => {
  it.each([
    ["a password field", { password: true }, "sign_in"],
    ["status 401", { status: 401 }, "sign_in"],
    ["a robot check frame", { check: true }, "robot_check"],
    ["a check sentence on a short page", { text: "Please confirm you’re human" }, "robot_check"],
    ["status 403", { status: 403 }, "blocked"],
    ["status 429", { status: 429 }, "blocked"],
    ["status 503", { status: 503 }, "blocked"],
    ["Chrome's error page", { errorPage: true }, "blocked"],
    ["a redirect to another host", { redirect: "https://evil.test/ad/3" }, "left_site"],
    ["a sign-in path", { redirect: `https://${HOST}/login.php` }, "sign_in"],
    ["a checkpoint path", { redirect: `https://${HOST}/checkpoint/` }, "robot_check"],
  ] as const)("on %s on the third offer, with no further page", async (_name, page, ending) => {
    const browser = fakeBrowser({ [ad(3)]: page }, { results: cards(6) });
    const result = await finish(start(browser));
    expect(result.ending).toBe(ending);
    expect(offerPages(browser)).toEqual([ad(1), ad(2), ad(3)]);
    expect(browser.readOffer).toHaveBeenCalledTimes(2);
    expect(result.offers).toHaveLength(2);
    expect(browser.shown()).toBe(ending === "left_site" ? 0 : 1);
  });

  it("on a redirect to another site the member also allowed, running nothing there", async () => {
    const other = "other-market.test";
    const browser = fakeBrowser({ [ad(2)]: { redirect: `https://${other}/ad/2` } }, { alsoAllowed: other });
    expect((await finish(start(browser))).ending).toBe("left_site");
    expect(browser.scripted()).toEqual([HOST]);
    expect(browser.readOffer).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["the look at the page", "read", "state"],
    ["typing the search", "fill", "search"],
    ["setting the filter", "fill", "distance"],
    ["reading the list", "read", "offers"],
    ["scrolling", "scroll", HOST],
    ["reading the offer", "read", "text"],
  ])("when the tab moves to another allowed site just before %s", async (_name, script, kind) => {
    const other = "other-market.test";
    const browser = fakeBrowser(
      { [`https://${other}/`]: { text: "SECRET $5. ".repeat(40), cards: cards(2) } },
      { alsoAllowed: other },
    );
    let last: unknown;
    let moved = false;
    browser.onScript((name, what) => {
      // The list's own reading comes without a look at the page before it.
      const alone = what !== "offers" || last !== "state";
      last = what;
      if (moved || name !== script || what !== kind || !alone) return;
      moved = true;
      browser.member(`https://${other}/`);
    });
    const run = runSearch({ wish: { ...wish, distanceKm: 10 }, site: HOST, signal: new AbortController().signal, deps: browser.deps });
    expect((await finish(run)).ending).toBe("left_site");
    expect(moved).toBe(true);
    expect(browser.sent.join()).not.toContain("SECRET");
    if (script === "fill") expect(browser.fill.mock.calls.map((c) => c[0])).not.toContain(kind);
  });

  it("when the search field is missing", async () => {
    const browser = fakeBrowser();
    browser.fill.mockReturnValue("no_field");
    expect((await finish(start(browser))).ending).toBe("no_search_field");
  });

  it("when the form is refused", async () => {
    const browser = fakeBrowser();
    browser.fill.mockReturnValue("refused");
    expect((await finish(start(browser))).ending).toBe("no_search_field");
    expect(browser.fill).toHaveBeenCalledTimes(1);
  });

  it("when the search changes nothing", async () => {
    const browser = fakeBrowser({}, { results: cards(3) });
    browser.fill.mockReturnValue("submitted");
    const result = await finish(start(browser));
    expect(result.ending).toBe("no_offers");
    expect(offerPages(browser)).toEqual([]);
  });

  it.each([
    ["unreachable", "home_unreachable"],
    ["disconnected", "disconnected"],
    ["no_home_model", "no_home_model"],
  ] as const)("before any page when the status says %s", async (code, ending) => {
    const browser = fakeBrowser();
    vi.mocked(browser.home.status).mockRejectedValue(new HomeError(code));
    expect((await finish(start(browser))).ending).toBe(ending);
    expect(browser.opened).toEqual([]);
  });

  it.each([
    [{ api: 2, model: "m", model_tested: true }, "mismatch"],
    [{ api: 1, model: null, model_tested: false }, "no_home_model"],
  ] as const)("before any page for %o", async (status, ending) => {
    const browser = fakeBrowser();
    vi.mocked(browser.home.status).mockResolvedValue(status);
    expect((await finish(start(browser))).ending).toBe(ending);
    expect(browser.opened).toEqual([]);
  });

  it("after the day's hundredth opening", async () => {
    const browser = fakeBrowser({}, { results: cards(5) });
    browser.counts.set(HOST, 97);
    const result = await finish(start(browser));
    expect(result.ending).toBe("day_limit");
    expect(browser.counts.get(HOST)).toBe(100);
    expect(offerPages(browser)).toEqual([ad(1)]);
  });

  it("before a tab when the day is used up", async () => {
    const browser = fakeBrowser();
    browser.counts.set(HOST, 100);
    expect((await finish(start(browser))).ending).toBe("day_limit");
    expect(browser.opened).toEqual([]);
  });

  it("after three offers in a row the model couldn't read", async () => {
    const browser = fakeBrowser({}, { results: cards(8) });
    browser.readOffer.mockRejectedValue(new HomeError("model_error"));
    const result = await finish(start(browser));
    expect(result.ending).toBe("model_unavailable");
    expect(result.leftOut.map((o) => o.reason)).toEqual(["unread", "unread", "unread"]);
  });

  it("not when a read one comes between", async () => {
    const browser = fakeBrowser({}, { results: cards(5) });
    const bad = new HomeError("model_error");
    browser.readOffer.mockRejectedValueOnce(bad).mockRejectedValueOnce(bad).mockResolvedValueOnce(fields()).mockRejectedValueOnce(bad).mockRejectedValueOnce(bad);
    expect((await finish(start(browser))).ending).toBe("done");
  });

  it("when the model is gone", async () => {
    const browser = fakeBrowser();
    browser.readOffer.mockRejectedValue(new HomeError("model_unavailable"));
    expect((await finish(start(browser))).ending).toBe("model_unavailable");
    expect(offerPages(browser)).toEqual([ad(1)]);
  });

  it("after one wait for a 429 from home", async () => {
    const browser = fakeBrowser();
    browser.readOffer.mockRejectedValue(new HomeError("rate_limited", 30));
    expect((await finish(start(browser))).ending).toBe("home_unreachable");
    expect(browser.readOffer).toHaveBeenCalledTimes(2);
  });

  it("leaves out one page that doesn't load, and ends on the second in a row", async () => {
    const one = fakeBrowser({ [ad(2)]: { slow: true } });
    const first = await finish(start(one));
    expect(first.ending).toBe("done");
    expect(first.leftOut.map((o) => o.reason)).toEqual(["not_loaded"]);
    const two = fakeBrowser({ [ad(2)]: { slow: true }, [ad(3)]: { slow: true } });
    expect((await finish(start(two))).ending).toBe("blocked");
  });
});

describe("the member", () => {
  it.each([
    ["during a page load", 16_000],
    ["during a pause", 9_000],
  ])("presses Stop %s: no further page", async (_name, at) => {
    const browser = fakeBrowser({}, { results: cards(8) });
    const controller = new AbortController();
    const run = start(browser, controller);
    await vi.advanceTimersByTimeAsync(at);
    const before = browser.opened.length;
    controller.abort();
    expect((await finish(run)).ending).toBe("stopped");
    expect(browser.opened).toHaveLength(before);
  });

  it("presses Stop during a model call", async () => {
    const browser = fakeBrowser();
    browser.readOffer.mockImplementation(() => new Promise(() => {}));
    const controller = new AbortController();
    const run = start(browser, controller);
    await vi.advanceTimersByTimeAsync(60_000);
    controller.abort();
    expect((await finish(run)).ending).toBe("stopped");
    expect(offerPages(browser)).toEqual([ad(1)]);
  });

  it.each([
    ["another site", "https://elsewhere.test/", "left_site"],
    ["another page of the site", `https://${HOST}/me/messages`, "left_page"],
    [null, null, "tab_closed"],
  ] as const)("goes to %s: nothing more is opened or read", async (_name, address, ending) => {
    const browser = fakeBrowser({}, { results: cards(4) });
    browser.readOffer.mockImplementationOnce(async () => {
      browser.member(address);
      return fields();
    });
    const result = await finish(start(browser));
    expect(result.ending).toBe(ending);
    expect(offerPages(browser)).toEqual([ad(1)]);
    expect(result.offers).toHaveLength(1);
  });

  it("may look at the results page again", async () => {
    const browser = fakeBrowser();
    browser.readOffer.mockImplementationOnce(async () => {
      browser.member(`https://${HOST}/search?q=bike&page=1#top`);
      return fields();
    });
    expect((await finish(start(browser))).ending).toBe("done");
  });

  it("starting a second run is refused", async () => {
    const first = fakeBrowser();
    const second = fakeBrowser();
    const running = start(first);
    const other = start(second);
    await vi.runAllTimersAsync();
    expect((await other).ending).toBe("busy");
    expect(second.opened).toEqual([]);
    expect((await running).ending).toBe("done");
  });
});

const item = (n: number) => `https://www.facebook.com/marketplace/item/${n}`;
const FB_SEARCH = "https://www.facebook.com/marketplace/search/?query=bike";
const facebook = (pages: Record<string, FakePage> = {}) =>
  fakeBrowser(
    { [FB_SEARCH]: { cards: [{ address: item(12345), title: "Bike", priceText: "$5" }] }, ...pages },
    { host: "www.facebook.com" },
  );
const facebookRun = (browser: Browser) => finish(start(browser, new AbortController(), "www.facebook.com"));

describe("an offer drawn after loading", () => {
  const long = "A good bike with a working light. ".repeat(10);

  it("is read once its text is there", async () => {
    const browser = fakeBrowser({ [ad(1)]: { drawnAfter: 2000, text: long } }, { results: cards(1) });
    const result = await finish(start(browser));
    expect(browser.sent).toEqual([long]);
    expect(result.offers).toHaveLength(1);
  });

  it("is read when its text stays the same on two looks", async () => {
    const text = (ms: number) => (ms < 1400 ? long : `${long} The seller's words.`);
    const growing = (ms: number) => (ms < 700 ? long.slice(0, 200 + ms / 10) : text(ms));
    const browser = fakeBrowser({ [ad(1)]: { text: growing } }, { results: cards(1) });
    await finish(start(browser));
    expect(browser.sent[0].length).toBeGreaterThanOrEqual(long.length);
  });

  it("goes home with a price alone, short as it is", async () => {
    const browser = fakeBrowser({ [ad(1)]: { text: "Lamp $5" } }, { results: cards(1) });
    await finish(start(browser));
    expect(browser.sent).toEqual(["Lamp $5"]);
  });

  it("that never comes is listed as unread, and three in a row end the run", async () => {
    const never = { drawnAfter: 600_000 };
    const browser = fakeBrowser({ [ad(1)]: never, [ad(2)]: never, [ad(3)]: never }, { results: cards(6) });
    const result = await finish(start(browser));
    expect(browser.readOffer).not.toHaveBeenCalled();
    expect(result.leftOut.map((o) => o.reason)).toEqual(["unread", "unread", "unread"]);
    expect(result.ending).toBe("model_unavailable");
  });

  it("that turns into a sign-in page ends the run", async () => {
    const browser = fakeBrowser({ [ad(1)]: { drawnAfter: 3000, password: true, text: "Sign in" } });
    expect((await finish(start(browser))).ending).toBe("sign_in");
    expect(browser.readOffer).not.toHaveBeenCalled();
  });

  it("is waited for no longer once the member presses Stop", async () => {
    const browser = fakeBrowser({ [ad(1)]: { drawnAfter: 600_000 } });
    const controller = new AbortController();
    let ended: RunResult | undefined;
    void start(browser, controller).then((r) => (ended = r));
    while (offerPages(browser).length === 0) await vi.advanceTimersByTimeAsync(100);
    await vi.advanceTimersByTimeAsync(2000);
    controller.abort();
    await vi.advanceTimersByTimeAsync(0);
    expect(ended?.ending).toBe("stopped");
  });

  it("warns when the site shows only the beginning", async () => {
    const browser = fakeBrowser({ [ad(1)]: { text: `$5\n${"Good bike. ".repeat(30)}\n... See more` } }, { results: cards(1) });
    expect((await finish(start(browser))).offers[0].warnings).toContain("long_text");
  });

  it("warns when its text was cut", async () => {
    const browser = fakeBrowser({ [ad(1)]: { text: "x".repeat(6001) } }, { results: cards(1) });
    const result = await finish(start(browser));
    expect(browser.sent[0]).toHaveLength(6000);
    expect(result.offers[0].warnings).toContain("long_text");
  });
});

describe("an offer's address", () => {
  it.each([
    ["gets a slash at the end", ad(1), `${ad(1)}/`],
    ["gets a title before its number", `https://${HOST}/itm/123456`, `https://${HOST}/itm/red-bike/123456`],
  ])("is still the offer's when it %s", async (_name, from, to) => {
    const one = [{ address: from, title: "Bike", priceText: "$5" }];
    const browser = fakeBrowser({ [from]: { drawnAfter: 1500, rewrite: { to, after: 300 } } }, { results: one });
    const result = await finish(start(browser));
    expect(result.ending).toBe("done");
    expect(result.offers).toHaveLength(1);
  });

  it.each([`https://${HOST}/`, `https://${HOST}/search?q=other`, `https://${HOST}/ads`])(
    "that leads to %s is gone and not read",
    async (to) => {
      const browser = fakeBrowser({ [ad(2)]: { redirect: to }, [`https://${HOST}/ads`]: {} });
      const result = await finish(start(browser));
      expect(result.ending).toBe("done");
      expect(result.leftOut.map((o) => [o.reason, o.links[0]])).toEqual([["gone", ad(2)]]);
      expect(browser.readOffer).toHaveBeenCalledTimes(2);
    },
  );

  it("that leads to another path with the same number is read", async () => {
    const browser = fakeBrowser({ [ad(2)]: { redirect: `https://${HOST}/listing/2` }, [`https://${HOST}/listing/2`]: {} });
    expect((await finish(start(browser))).offers).toHaveLength(3);
  });

  it.each(["category/bikes", "item/67890"])("that leads to Facebook's %s is gone", async (to) => {
    const browser = facebook({ [item(12345)]: { redirect: `https://www.facebook.com/marketplace/${to}` } });
    const result = await facebookRun(browser);
    expect(result.leftOut.map((o) => o.reason)).toEqual(["gone"]);
    expect(browser.readOffer).not.toHaveBeenCalled();
  });

  it("the run won't open is listed, without a link", async () => {
    const refused = { address: `https://${HOST}/ad/logout`, title: "Odd one", priceText: "$1" };
    const browser = fakeBrowser({}, { results: [refused, ...cards(1)] });
    const result = await finish(start(browser));
    expect(result.leftOut).toMatchObject([{ title: "Odd one", reason: "refused", links: [] }]);
    expect(offerPages(browser)).toEqual([ad(1)]);
  });
});

describe("a typed site that answers with www", () => {
  it("is searched there, and counted as one site", async () => {
    const www = `www.${HOST}`;
    const one = [{ address: `https://${www}/ad/1`, title: "Bike", priceText: "$5" }];
    const browser = fakeBrowser(
      { [`https://${HOST}/`]: { redirect: `https://${www}/` } },
      { host: www, alsoAllowed: HOST, results: one },
    );
    const result = await finish(start(browser));
    expect(result.ending).toBe("done");
    expect(result.offers).toHaveLength(1);
    expect(browser.counts.get(HOST)).toBe(3);
  });
});

describe("a page that is still drawing", () => {
  const teaser = { address: ad(99), title: "Teaser", priceText: "$1" };

  it("does not pass the front page's late offers off as results", async () => {
    const browser = fakeBrowser({ [`https://${HOST}/`]: { cards: (ms) => (ms < 300 ? [] : [teaser]) } });
    browser.fill.mockReturnValue("submitted");
    expect((await finish(start(browser))).ending).toBe("no_offers");
    expect(offerPages(browser)).toEqual([]);
  });

  it("needs new offers twice while the address stays", async () => {
    let sentAt = Infinity;
    const flicker = () => {
      const ms = Date.now() - sentAt;
      return ms > 300 && ms < 900 ? [cards(1)[0]] : [teaser];
    };
    const browser = fakeBrowser({ [`https://${HOST}/`]: { cards: flicker } });
    browser.fill.mockImplementation(() => ((sentAt = Date.now()), "submitted"));
    expect((await finish(start(browser))).ending).toBe("no_offers");
    expect(offerPages(browser)).toEqual([]);
  });

  it("takes the results path once the address has settled", async () => {
    const results = `https://${HOST}/search?q=bike`;
    const browser = fakeBrowser({ [results]: { cards: cards(2), rewrite: { to: `https://${HOST}/found/bike`, after: 700 } } });
    expect((await finish(start(browser))).ending).toBe("done");
    expect(offerPages(browser)).toHaveLength(2);
  });

  it("on a recipe's results survives a script that fails once", async () => {
    const browser = facebook();
    const run_ = browser.deps.scripting.run;
    let failed = false;
    browser.deps.scripting.run = async (id, func, args) => {
      if (args[0] === "offers" && !failed) {
        failed = true;
        throw new Error("Frame with ID 0 was removed.");
      }
      return run_(id, func, args);
    };
    expect((await facebookRun(browser)).ending).toBe("done");
  });
});

describe("a filter", () => {
  const far: Wish = { ...wish, distanceKm: 10 };
  async function filtered(after: ReturnType<typeof cards>, answer = "set"): Promise<string[]> {
    const browser = fakeBrowser();
    const results = `https://${HOST}/search?q=bike`;
    const search = browser.fill.getMockImplementation()!;
    browser.fill.mockImplementation((kind) => {
      if (kind !== "distance") return search(kind);
      browser.pages[results] = { cards: after };
      if (answer === "lost") throw new Error("Frame was removed.");
      return answer;
    });
    const result = await finish(runSearch({ wish: far, site: HOST, signal: new AbortController().signal, deps: browser.deps }));
    return result.offers[0].warnings;
  }

  it("that only adds offers did not count", async () => {
    expect(await filtered(cards(5))).toContain("place_not_checked");
  });

  it("set wider than asked for leaves the place unchecked", async () => {
    expect(await filtered(cards(2), "wider")).toContain("place_not_checked");
  });

  it("whose answer got lost leaves the place unchecked", async () => {
    expect(await filtered(cards(2), "lost")).toContain("place_not_checked");
  });

  it("that takes offers away counted", async () => {
    expect(await filtered(cards(2))).not.toContain("place_not_checked");
  });
});
