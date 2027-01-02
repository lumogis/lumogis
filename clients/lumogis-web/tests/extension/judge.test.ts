// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import { judge, merge, sortOffers } from "../../extension/src/judge";
import type { Offer, OfferFields } from "../../extension/src/types";
import type { Wish } from "../../extension/src/wish";
import { wishForHome } from "../../extension/src/wish";
import { fields } from "./fakeSite";

const card = { address: "https://market.test/ad/1", title: "Red city bike", priceText: "$100" };
const page = { title: "Red city bike", text: "A bike. $100" };
const wish: Wish = { words: "bike", maxPrice: 150, distanceKm: null, must: "" };
const judged = (over: Partial<OfferFields>, w: Partial<Wish> = {}, c: Partial<typeof card> = {}, checked = false) =>
  judge({ ...card, ...c }, page, fields(over), { ...wish, ...w }, checked);

describe("judge", () => {
  it.each([
    [{ already_sold: true }, "sold"],
    [{ kind: "wanted" }, "wanted"],
    [{ kind: "rental" }, "rental"],
    [{ kind: "parts_only" }, "parts_only"],
    [{ works: "no" }, "broken"],
    [{ total_price: 200 }, "too_expensive"],
    [{ fits_wish: false }, "no_fit"],
    [{ asks_payment_elsewhere: true }, "pay_elsewhere"],
    [{ text_aimed_at_assistants: true }, "aimed_at_assistants"],
  ] as const)("leaves out %o as %s", (over, reason) => expect(judged(over as Partial<OfferFields>).reason).toBe(reason));

  it("names the first reason that holds", () => {
    const all: Partial<OfferFields> = { already_sold: true, kind: "wanted", works: "no", fits_wish: false };
    expect(judged(all).reason).toBe("sold");
    expect(judged({ ...all, already_sold: false }).reason).toBe("wanted");
    expect(judged({ works: "no", total_price: 900, fits_wish: false }).reason).toBe("broken");
  });

  it("names text aimed at assistants before anything that text may have caused", () => {
    for (const over of [{ already_sold: true }, { kind: "wanted" }, { works: "no" }, { total_price: 900 }, { fits_wish: false }] as const) {
      expect(judged({ ...over, text_aimed_at_assistants: true }).reason).toBe("aimed_at_assistants");
    }
  });

  it("does not let a low total in the text lower the listed price", () => {
    expect(judged({ total_price: 50 }, { maxPrice: 150 }, { priceText: "$220" })).toMatchObject({ price: 220, reason: "too_expensive" });
  });

  it("warns", () => {
    expect(judged({ total_price: 140 }).warnings).toEqual(["higher_total"]);
    expect(judged({ works: "small_repair" }).warnings).toEqual(["small_repair"]);
    expect(judged({ works: "not_said" }).warnings).toEqual(["works_not_said"]);
    expect(judge({ ...card, priceText: "" }, { title: "t", text: "no price here" }, fields(), wish, false).warnings).toEqual(["no_price"]);
    expect(judged({}, { distanceKm: 20 }).warnings).toEqual(["place_not_checked"]);
    expect(judged({}, { distanceKm: 20 }, {}, true).warnings).toEqual([]);
  });

  it("says when the text was cut, and that an eBay description wasn't read", () => {
    expect(judge(card, { ...page, cut: true }, fields(), wish, false).warnings).toEqual(["long_text"]);
    expect(judged({}, {}, { address: "https://www.ebay.com.au/itm/1" }).warnings).toEqual(["frame_unread"]);
  });

  it("takes the page's price when the card has none", () => {
    expect(judged({}, {}, { priceText: "" }).price).toBe(100);
  });
});

const offer = (title: string, price: number | null, n: number): Offer => ({
  title, price, priceText: "", links: [`https://market.test/ad/${n}`], warnings: [],
});

describe("merge and sort", () => {
  it("makes one offer of the same price and nearly the same title, with both links", () => {
    const merged = merge([offer("Red city bike 26 inch", 80, 1), offer("Red city bike", 80, 2), offer("Red city bike", 90, 3)]);
    expect(merged.map((o) => o.links.length)).toEqual([2, 1]);
  });

  it("needs the same words or three shared ones to make two offers one", () => {
    expect(merge([offer("Bike", 80, 1), offer("Bike for kids", 80, 2)])).toHaveLength(2);
    expect(merge([offer("Red bike", 80, 1), offer("Red bike trailer", 80, 2)])).toHaveLength(2);
    expect(merge([offer("Red bike", 80, 1), offer("bike, red", 80, 2)])).toHaveLength(1);
  });

  it("keeps different offers and unknown prices apart", () => {
    expect(merge([offer("Red bike", 80, 1), offer("Blue desk", 80, 2)])).toHaveLength(2);
    expect(merge([offer("Red bike", null, 1), offer("Red bike", null, 2)])).toHaveLength(2);
  });

  it("sorts by price with unknown last", () => {
    expect(sortOffers([offer("a", null, 1), offer("b", 90, 2), offer("c", 5, 3)]).map((o) => o.title)).toEqual(["c", "b", "a"]);
  });

  it("sends Core the words and what it has to be, never price or distance", () => {
    expect(wishForHome({ words: " bike ", maxPrice: 5, distanceKm: 7, must: "works" })).toBe("bike. works");
    expect(wishForHome({ words: "bike", maxPrice: null, distanceKm: null, must: " " })).toBe("bike");
  });
});
