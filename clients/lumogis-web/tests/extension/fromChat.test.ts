// @vitest-environment node
// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// A search asked for in chat: what it asks home, what it accepts from home, how it ends and what
// it sends back. The browser is fakeSite.ts with its real `runSearch`; time is faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { closeLeftWindow, endWindow } from "../../extension/src/browserDeps";
import { disconnect } from "../../extension/src/connection";
import { askHome, type FromChatDeps } from "../../extension/src/fromChat";
import { HomeError, homeFor, type SearchHome, type SearchResult, type TakenSearch } from "../../extension/src/home";
import { isSwitchedOn, keepAlarm, setSwitch } from "../../extension/src/switch";
import { fakeChrome, KEY } from "./fakeChrome";
import { cards, fakeBrowser, fields, type FakePage } from "./fakeSite";

const FB = "www.facebook.com";
const RESULTS = `https://${FB}/marketplace/search/?query=bike`;
const item = (n: number) => `https://${FB}/marketplace/item/${n}`;
const items = (n: number) => cards(n).map((c, i) => ({ ...c, address: item(i + 1) }));
const ID = "0b9f6f0e-0000-4000-8000-000000001211";
const search = (over: object = {}): TakenSearch => ({ id: ID, site: "facebook", words: "bike", max_price: null, ...over });

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function world(options: { results?: ReturnType<typeof items>; pages?: Record<string, FakePage>; taken?: TakenSearch | null } = {}) {
  const browser = fakeBrowser(
    { [RESULTS]: { cards: options.results ?? items(3) }, ...options.pages },
    { host: FB },
  );
  const sent: SearchResult[] = [];
  const home = {
    ...browser.home,
    take: vi.fn(async (_sites: string[], _busy: boolean) => (options.taken === undefined ? search() : options.taken)),
    alive: vi.fn(async (_id: string, _done: number, _total: number) => true),
    result: vi.fn(async (_id: string, result: SearchResult) => void sent.push(result)),
  } satisfies SearchHome;
  let off = (): void => {};
  const deps: FromChatDeps = {
    switchedOn: vi.fn(async () => true),
    searching: vi.fn(async () => false),
    sites: vi.fn(async () => ({ allowed: [FB], told: [FB] })),
    language: "en-AU",
    home,
    runDeps: vi.fn(() => ({ ...browser.deps, home })),
    endWindow: vi.fn(async () => {}),
    closeLeftWindow: vi.fn(async () => {}),
    onSwitchedOff: (stop) => {
      off = stop;
      return () => {};
    },
    keepAwake: vi.fn(),
  };
  const ask = async (): Promise<void> => {
    const done = askHome(deps);
    await vi.runAllTimersAsync();
    await done;
  };
  return { browser, deps, home, sent, ask, switchOff: () => off() };
}

describe("what is asked of home", () => {
  it("asks nothing while the switch is off", async () => {
    const w = world();
    vi.mocked(w.deps.switchedOn).mockResolvedValue(false);
    await w.ask();
    expect(w.home.take).not.toHaveBeenCalled();
    expect(w.browser.opened).toEqual([]);
  });

  it.each([
    ["no allowed site", { allowed: [], told: [FB] }],
    ["no site with an accepted warning", { allowed: [FB], told: [] }],
    ["only a typed site", { allowed: ["market.test"], told: ["market.test"] }],
  ])("still asks, naming no site, with %s", async (_name, sites) => {
    const w = world({ taken: null });
    vi.mocked(w.deps.sites).mockResolvedValue(sites);
    await w.ask();
    expect(w.home.take).toHaveBeenCalledWith([], false);
    expect(w.browser.opened).toEqual([]);
  });

  it("names only the sites that are allowed and accepted", async () => {
    const w = world({ taken: null });
    vi.mocked(w.deps.sites).mockResolvedValue({
      allowed: [FB, "www.ebay.de", "www.gumtree.com.au"],
      told: [FB, "www.ebay.de", "www.ebay.com.au"],
    });
    await w.ask();
    expect(w.home.take).toHaveBeenCalledWith(["facebook", "ebay"], false);
  });

  it("says busy while a search runs, and runs nothing then", async () => {
    const w = world();
    vi.mocked(w.deps.searching).mockResolvedValue(true);
    await w.ask();
    expect(w.home.take).toHaveBeenCalledWith(["facebook"], true);
    expect(w.browser.opened).toEqual([]);
    expect(w.deps.closeLeftWindow).not.toHaveBeenCalled();
    expect(w.home.result).not.toHaveBeenCalled();
  });

  it("does nothing more when home doesn't answer", async () => {
    const w = world();
    w.home.take.mockRejectedValue(new HomeError("unreachable"));
    await w.ask();
    expect(w.browser.opened).toEqual([]);
  });
});

describe("what is accepted from home", () => {
  it.each([
    ["an address as site", { site: "https://evil.test/" }],
    ["a host as site", { site: FB }],
    ["a site that isn't allowed", { site: "gumtree" }],
    ["200 characters", { words: "a".repeat(200) }],
    ["no words", { words: " \n " }],
    ["words that are no text", { words: ["bike"] }],
    ["a price of -1", { max_price: -1 }],
    ["a price as text", { max_price: "5" }],
    ["no price field", { max_price: undefined }],
  ])("runs nothing for %s", async (_name, over) => {
    const w = world({ taken: search(over) });
    await w.ask();
    expect(w.browser.opened).toEqual([]);
    expect(w.sent).toEqual([{ ending: "mismatch", offers: [], left_out: {} }]);
  });

  it("ignores an id that would change the address", async () => {
    const w = world({ taken: search({ id: "../read-offer" }) });
    await w.ask();
    expect(w.browser.opened).toEqual([]);
    expect(w.home.result).not.toHaveBeenCalled();
  });

  it("takes control characters out of the words and hands the price to the site's address", async () => {
    const w = world({ taken: search({ words: " bi\u0000ke\u009f ", max_price: 99.5 }) });
    await w.ask();
    expect(w.browser.opened[0]!.address).toBe(`https://${FB}/marketplace/search/?query=bi+ke&maxPrice=100`);
  });

  it.each([
    ["en-AU", ["www.ebay.com.au", "www.ebay.de"], "www.ebay.com.au"],
    ["en-AU", ["www.ebay.de", "www.ebay.co.uk"], "www.ebay.co.uk"],
    ["de-DE", ["www.ebay.com.au", "www.ebay.de"], "www.ebay.de"],
  ])("searches eBay on the member's country when allowed (%s, %s)", async (language, hosts, expected) => {
    const w = world({ taken: search({ site: "ebay" }) });
    w.deps.language = language;
    vi.mocked(w.deps.sites).mockResolvedValue({ allowed: hosts, told: hosts });
    await w.ask();
    expect(w.deps.runDeps).toHaveBeenCalledWith(expected);
  });
});

describe("a run from chat", () => {
  it("sends signs of life with the progress and the offers once, then closes its window", async () => {
    const w = world({ results: items(5) });
    await w.ask();
    expect(w.home.alive.mock.calls[0]).toEqual([ID, expect.any(Number), 5]);
    expect(w.sent).toHaveLength(1);
    expect(w.sent[0]).toMatchObject({ ending: "done", left_out: {} });
    expect(w.sent[0]!.offers.map((o) => o.price)).toEqual([1, 2, 3, 4, 5]);
    expect(w.deps.endWindow).toHaveBeenCalledExactlyOnceWith(true);
    expect(w.deps.keepAwake).toHaveBeenCalled();
    // Nothing goes on after the result.
    expect(vi.getTimerCount()).toBe(0);
  });

  it("stops when home says so, and sends what was found so far", async () => {
    const w = world({ results: items(8) });
    w.home.alive.mockResolvedValueOnce(true).mockResolvedValue(false);
    await w.ask();
    expect(w.sent[0]!.ending).toBe("stopped");
    expect(w.sent[0]!.offers.length).toBeGreaterThan(0);
    expect(w.sent[0]!.offers.length).toBeLessThan(8);
    expect(w.deps.endWindow).toHaveBeenCalledWith(true);
  });

  it("goes on when a sign of life fails", async () => {
    const w = world({ results: items(5) });
    w.home.alive.mockRejectedValue(new HomeError("unreachable"));
    await w.ask();
    expect(w.sent[0]!.ending).toBe("done");
  });

  it("stops when the switch goes off or the connection goes", async () => {
    const w = world({ results: items(8) });
    setTimeout(() => w.switchOff(), 12_000);
    await w.ask();
    expect(w.sent[0]!.ending).toBe("stopped");
    expect(w.browser.opened.length).toBeLessThan(9);
  });

  it("opens nothing when the switch went off while asking", async () => {
    const w = world();
    vi.mocked(w.deps.switchedOn).mockResolvedValueOnce(true).mockResolvedValue(false);
    await w.ask();
    expect(w.browser.opened).toEqual([]);
    expect(w.sent[0]!.ending).toBe("stopped");
  });

  it("leaves the window open after any other ending", async () => {
    const w = world({ pages: { [item(1)]: { password: true } } });
    await w.ask();
    expect(w.sent[0]!.ending).toBe("sign_in");
    expect(w.deps.endWindow).toHaveBeenCalledExactlyOnceWith(false);
  });

  it("ends busy when the panel took the lock in the same second", async () => {
    const w = world();
    let release = (): void => {};
    const held = w.browser.deps.locks.request("lumogis-search", { ifAvailable: true }, () => new Promise<void>((r) => (release = r)));
    await w.ask();
    expect(w.sent[0]!.ending).toBe("busy");
    release();
    await held;
  });

  it("sends the result again after 5, 15 and 45 seconds, then gives up, alive until then", async () => {
    const w = world();
    const times: number[] = [];
    w.home.result.mockImplementation(async () => {
      times.push(Date.now());
      throw new HomeError("unreachable");
    });
    await w.ask();
    expect(times.slice(1).map((t, i) => t - times[i]!)).toEqual([5000, 15_000, 45_000]);
    expect(w.home.alive.mock.calls.length).toBeGreaterThan(5);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("sends the result once when Core has ended the search", async () => {
    const w = world();
    w.home.result.mockRejectedValue(new HomeError("gone"));
    await w.ask();
    expect(w.home.result).toHaveBeenCalledTimes(1);
  });

  it("writes the result Core's test reads: long lines, many addresses, 200 refused cards", async () => {
    const words = (n: number) => `Blue road bike number ${n} ${"with a very long description ".repeat(20)}`;
    const twelve = Array.from({ length: 12 }, (_, i) => ({
      address: item(i + 1),
      title: words(i % 2),
      priceText: `$${1500 + (i % 2)} ${"or nearest offer, pick up only ".repeat(10)}`,
    }));
    const refused = Array.from({ length: 200 }, (_, i) => ({ address: `https://${FB}/profile/${i}`, title: "x", priceText: "$1" }));
    const w = world({ results: [...twelve, ...refused] });
    w.browser.readOffer.mockResolvedValue(fields({ works: "not_said" }));
    await w.ask();
    const [body] = w.sent;
    expect(body!.left_out).toEqual({ refused: 200 });
    expect(body!.offers.map((o) => o.links.length)).toEqual([5, 5]);
    expect(Math.max(...body!.offers.flatMap((o) => [o.title.length, o.price_text.length]))).toBeLessThanOrEqual(300);
    await expect(`${JSON.stringify(body, null, 2)}\n`).toMatchFileSnapshot("../fixtures/browser-search-result.json");
  });

  it("cuts by characters and drops a price Core can't take", async () => {
    const w = world({ results: [{ address: item(1), title: `${"a".repeat(299)}😀😀`, priceText: "$9999999999" }] });
    await w.ask();
    expect(w.sent[0]!.offers[0]).toMatchObject({ title: `${"a".repeat(299)}`, price: null });
  });
});

describe("the window of a run", () => {
  function tabs(url: string | undefined) {
    const made = fakeChrome();
    const remove = vi.fn(async () => {});
    Object.assign(made.chrome, { tabs: { remove, get: vi.fn(async () => ({ url })) } });
    made.session.ownTab = { id: 7, host: FB };
    return { ...made, remove };
  }

  it("is closed after a run that says so, and kept otherwise", async () => {
    const kept = tabs(RESULTS);
    await endWindow(false);
    expect(kept.remove).not.toHaveBeenCalled();
    expect(kept.session).toEqual({});

    const closed = tabs(RESULTS);
    await endWindow(true);
    expect(closed.remove).toHaveBeenCalledWith(7);
  });

  it.each([
    ["on the results", RESULTS, 1],
    ["on an offer", item(7), 1],
    ["not yet anywhere", "about:blank", 1],
    ["in the member's messages", `https://${FB}/messages/t/1`, 0],
    ["on the front page of the site", `https://${FB}/`, 0],
    ["taken elsewhere", "https://bank.test/marketplace/item/1", 0],
    ["without an address", undefined, 0],
  ])("is closed only on a page of the run: %s", async (_name, url, closes) => {
    for (const end of [() => endWindow(true), closeLeftWindow]) {
      const made = tabs(url);
      await end();
      expect(made.remove).toHaveBeenCalledTimes(closes);
      expect(made.session).toEqual({});
    }
  });
});

describe("the window of a run on Gumtree, which types its search", () => {
  const GUM = "www.gumtree.com.au";

  it.each([
    ["on the front page, where it types", "/", 1],
    ["on the results", "/s-drone/k0", 1],
    ["on the results of a category", "/s-cars/toyota/k0c18320?price=0.00__900.00", 1],
    ["on an offer", "/s-ad/sydney/drones/dji/1", 1],
    ["posting an ad", "/p-post-ad.html", 0],
    ["in the member's messages", "/m-messages.html", 0],
    ["on another list", "/s-saved-searches", 0],
  ])("%s", async (_name, path, closes) => {
    const made = fakeChrome();
    const remove = vi.fn(async () => {});
    Object.assign(made.chrome, { tabs: { remove, get: vi.fn(async () => ({ url: `https://${GUM}${path}` })) } });
    made.session.ownTab = { id: 7, host: GUM };
    await endWindow(true);
    expect(remove).toHaveBeenCalledTimes(closes);
  });
});

describe("the switch", () => {
  it("is off at first, sets the alarm when on, and Disconnect turns it off", async () => {
    const { alarms, local } = fakeChrome({ local: { connection: { origin: "http://home.test", key: KEY } } });
    expect(await isSwitchedOn()).toBe(false);
    await keepAlarm();
    expect(alarms.size).toBe(0);
    await setSwitch(true);
    expect([...alarms]).toEqual([["fromChat", { periodInMinutes: expect.any(Number) }]]);
    await disconnect();
    expect(await isSwitchedOn()).toBe(false);
    expect(alarms.size).toBe(0);
    expect(local).toEqual({});
  });
});

describe("the calls home", () => {
  const answer = (status: number, body?: unknown) =>
    vi.fn(async (_address: RequestInfo | URL, _init?: RequestInit) => new Response(body === undefined ? null : JSON.stringify(body), { status }));
  const at = (fetchImpl: ReturnType<typeof answer>) => homeFor({ origin: "http://home.test", key: KEY }, fetchImpl);
  const sentBy = (fetchImpl: ReturnType<typeof answer>) => [String(fetchImpl.mock.calls[0]![0]), fetchImpl.mock.calls[0]![1]!.body];

  it("takes a search, gives signs of life and sends the result", async () => {
    const take = answer(200, { search: search() });
    expect(await at(take).take(["facebook"], false)).toEqual(search());
    expect(sentBy(take)).toEqual(["http://home.test/api/v1/browser/searches/take", '{"sites":["facebook"],"busy":false}']);
    expect(await at(answer(200, { search: null })).take(["facebook"], true)).toBeNull();

    const alive = answer(200, { go_on: false });
    expect(await at(alive).alive(ID, 3, 12)).toBe(false);
    expect(sentBy(alive)).toEqual([`http://home.test/api/v1/browser/searches/${ID}/alive`, '{"done":3,"total":12}']);

    const result = answer(204);
    await at(result).result(ID, { ending: "done", offers: [], left_out: {} });
    expect(sentBy(result)[0]).toBe(`http://home.test/api/v1/browser/searches/${ID}/result`);
    await expect(at(answer(404, {})).result(ID, { ending: "done", offers: [], left_out: {} })).rejects.toMatchObject({ code: "gone" });
  });
});
