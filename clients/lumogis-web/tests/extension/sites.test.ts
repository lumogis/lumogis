// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Lock 3: an address is only opened when code made it or it passed this check.

import { afterEach, describe, expect, it, vi } from "vitest";

import { isOfferAddress, recipeFor } from "../../extension/src/sites";
import { fakeChrome } from "./fakeChrome";
import { allowedSites, allowSite, removeSite, siteFromInput } from "../../extension/src/siteAccess";

const FB = "www.facebook.com";
const facebook = recipeFor(FB)!;
const item = facebook.offerPath;

describe("isOfferAddress", () => {
  it("takes an offer on the allowed host", () => {
    expect(isOfferAddress("https://www.facebook.com/marketplace/item/123/", FB, item)).toBe(true);
    expect(isOfferAddress("https://market.test/ad/red-bike-42", "market.test", null)).toBe(true);
  });

  it.each([
    "http://www.facebook.com/marketplace/item/1/",
    "https://m.facebook.com/marketplace/item/1/",
    "https://www.facebook.com.evil.test/marketplace/item/1/",
    "https://www.facebook.com@evil.test/marketplace/item/1/",
    "https://someone@www.facebook.com/marketplace/item/1/",
    "https://www.facebook.com:8443/marketplace/item/1/",
    "javascript:alert(1)",
    "https://www.facebook.com/marketplace/item/1/../../logout",
    "https://www.facebook.com/marketplace/item/1/%2e%2e/%2e%2e/logout",
    "https://www.facebook.com/marketplace/item/1/delete",
    "https://www.facebook.com/marketplace/item/1/?action=Delete",
    "https://www.facebook.com/marketplace/item/1/?logout=1",
    "https://www.facebook.com/marketplace/item/1/L%C3%B6schen",
    "https://www.facebook.com/marketplace/item/1/?q=" + "a".repeat(2000),
    "https://www.facebook.com/marketplace/you/selling",
  ])("refuses %s", (address) => expect(isOfferAddress(address, FB, item)).toBe(false));

  it("splits words apart only on a site without a recipe, where titles aren't known", () => {
    expect(isOfferAddress("https://market.test/ad/add-to-cart", "market.test", null)).toBe(false);
    expect(isOfferAddress("https://market.test/do.php?go=user_logout", "market.test", null)).toBe(false);
    const ebay = recipeFor("www.ebay.de")!;
    expect(isOfferAddress("https://www.ebay.de/itm/bike-buy-now/123", "www.ebay.de", ebay.offerPath)).toBe(true);
  });

  it.each([
    ["ad/brass-bell-buy-sell-collectable-4411", true],
    ["ad/add-on-rack-for-bike-99", true],
    ["ad/save-the-date-frame", false],
    ["ad/bike-to-save", true],
    ["ad/7/delete", false],
    ["delete-item.php", false],
    ["account/logout.php", false],
  ])("on a site without a recipe, a word counts whole or first in a part without digits: %s", (path, open) =>
    expect(isOfferAddress(`https://market.test/${path}`, "market.test", null)).toBe(open),
  );

  it.each(["unsubscribe", "reserve", "reservieren"])("refuses an address that says %s", (word) => {
    expect(isOfferAddress(`https://market.test/ad/7/${word}`, "market.test", null)).toBe(false);
    expect(isOfferAddress(`https://www.facebook.com/marketplace/item/1/?action=${word}`, FB, item)).toBe(false);
  });

  it("takes \"order\", a common way to sort", () => {
    expect(isOfferAddress("https://market.test/ad/7?order=price", "market.test", null)).toBe(true);
  });

  it("refuses what isn't text", () => {
    expect(isOfferAddress({ toString: () => "https://market.test/a/1" }, "market.test", null)).toBe(false);
  });
});

describe("recipes", () => {
  it("put the words into the address as words, whatever they hold", () => {
    const address = new URL(facebook.searchAddress!(FB, 'bike & "lamp" #1', 80.5));
    expect(address.pathname).toBe("/marketplace/search/");
    expect(address.searchParams.get("query")).toBe('bike & "lamp" #1');
    expect(address.searchParams.get("maxPrice")).toBe("81");
    expect(address.hash).toBe("");
    const ebay = new URL(recipeFor("www.ebay.com.au")!.searchAddress!("www.ebay.com.au", "a&_udhi=1#", null));
    expect([...ebay.searchParams]).toEqual([["_nkw", "a&_udhi=1#"], ["LH_BIN", "1"]]);
  });

  it("search eBay for fixed prices only", () => {
    const address = new URL(recipeFor("www.ebay.de")!.searchAddress!("www.ebay.de", "bike", 90));
    expect(address.searchParams.get("LH_BIN")).toBe("1");
  });

  it("know only the written-out eBay hosts", () => {
    expect(recipeFor("www.ebay.evil.test")).toBeUndefined();
    expect(recipeFor("www.gumtree.com.au")?.searchAddress).toBeUndefined();
  });
});

describe("a typed site", () => {
  it.each([
    ["kleinanzeigen.de", "kleinanzeigen.de"],
    ["  https://www.Trademe.co.nz/a/search?q=1 ", "www.trademe.co.nz"],
  ])("takes %s", (input, host) => expect(siteFromInput(input, "lumogis.home.arpa")).toEqual({ host }));

  it.each([
    ["gumtree.com.au", "www.gumtree.com.au"],
    ["ebay.com.au", "www.ebay.com.au"],
    ["https://facebook.com/marketplace", "www.facebook.com"],
    ["m.facebook.com", "www.facebook.com"],
  ])("maps the short form %s of a known site", (input, host) => expect(siteFromInput(input, "lumogis.home.arpa")).toEqual({ host }));

  it("refuses the home with or without www", () => {
    expect(siteFromInput("www.lumogis.example", "lumogis.example")).toHaveProperty("error");
    expect(siteFromInput("lumogis.example", "www.lumogis.example")).toHaveProperty("error");
  });

  it.each([
    "http://kleinanzeigen.de", "localhost", "https://192.168.1.5/", "https://2130706433/", "https://[::1]/",
    "intranet", "https://lumogis.home.arpa/x", "lumogis.home.arpa.", "https://a.test:8443", "not an address",
  ])("refuses %s", (input) => expect(siteFromInput(input, "lumogis.home.arpa")).toHaveProperty("error"));
});

describe("an allowed site", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is asked for with and without www in one question, listed once and given back whole", async () => {
    const { calls } = fakeChrome();
    await allowSite("kleinanzeigen.de");
    expect(calls).toEqual(["ask https://kleinanzeigen.de/*,https://www.kleinanzeigen.de/*"]);
    expect(await allowedSites(null)).toEqual(["kleinanzeigen.de"]);
    await removeSite("kleinanzeigen.de");
    expect(await allowedSites(null)).toEqual([]);
  });

  it("is asked for alone when it is a known one", async () => {
    const { calls } = fakeChrome();
    await allowSite("www.gumtree.com.au");
    expect(calls).toEqual(["ask https://www.gumtree.com.au/*"]);
  });
});
