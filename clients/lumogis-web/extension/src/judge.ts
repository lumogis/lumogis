// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Code, not the model, decides what fits: pure functions over one card, its page and the fields.

import type { Card, OfferFields, Offer, PageText } from "./types";
import { parsePrice } from "./money";
import { recipeFor } from "./sites";
import type { Wish } from "./wish";

export type Reason =
  | "sold" | "wanted" | "rental" | "parts_only" | "broken" | "too_expensive" | "no_fit"
  | "pay_elsewhere" | "aimed_at_assistants" | "unread" | "not_loaded" | "gone" | "refused";

export type Warning = "higher_total" | "small_repair" | "works_not_said" | "no_price" | "place_not_checked"
  | "long_text" | "frame_unread";

function reasonFor(fields: OfferFields, price: number | null, wish: Wish): Reason | undefined {
  // First: such a text may have set the other fields.
  if (fields.text_aimed_at_assistants) return "aimed_at_assistants";
  if (fields.already_sold) return "sold";
  if (fields.kind === "wanted") return "wanted";
  if (fields.kind === "rental") return "rental";
  if (fields.kind === "parts_only") return "parts_only";
  if (fields.works === "no") return "broken";
  if (price !== null && wish.maxPrice !== null && price > wish.maxPrice) return "too_expensive";
  if (!fields.fits_wish) return "no_fit";
  if (fields.asks_payment_elsewhere) return "pay_elsewhere";
  return undefined;
}

export function judge(card: Card, page: PageText, fields: OfferFields, wish: Wish, distanceChecked: boolean): Offer {
  const listed = parsePrice(card.priceText) ?? parsePrice(page.text);
  const known = [listed, fields.total_price].filter((p): p is number => p !== null);
  // The higher of the two: a text can name a low total to look cheap, or a higher real one.
  const price = known.length ? Math.max(...known) : null;
  const reason = reasonFor(fields, price, wish);
  const warnings: Warning[] = [];
  if (!reason) {
    if (listed !== null && fields.total_price !== null && fields.total_price > listed) warnings.push("higher_total");
    if (fields.works === "small_repair") warnings.push("small_repair");
    if (fields.works === "not_said") warnings.push("works_not_said");
    if (price === null) warnings.push("no_price");
    if (wish.distanceKm !== null && !distanceChecked) warnings.push("place_not_checked");
    if (page.cut) warnings.push("long_text");
    const site = recipeFor(new URL(card.address).host);
    if (site?.warning) warnings.push(site.warning);
  }
  return {
    title: card.title || page.title,
    priceText: card.priceText,
    price,
    links: [card.address],
    ...(reason ? { reason } : {}),
    warnings,
  };
}

const words = (title: string): string[] => [...new Set(title.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [])];

function same(a: Offer, b: Offer): boolean {
  if (a.price === null || a.price !== b.price) return false;
  const [short, long] = [words(a.title), words(b.title)].sort((x, y) => x.length - y.length);
  if (!short.length) return false;
  const shared = short.filter((w) => long.includes(w)).length;
  // One or two shared words say too little: "Bike" is in every bike's title.
  const enough = shared >= 3 || (shared === short.length && short.length === long.length);
  return enough && shared / short.length >= 0.8;
}

/** The same offer posted twice is shown once, with both links. */
export function merge(offers: readonly Offer[]): Offer[] {
  const out: Offer[] = [];
  for (const offer of offers) {
    const at = out.findIndex((o) => same(o, offer));
    if (at < 0) out.push(offer);
    else out[at] = { ...out[at], links: [...out[at].links, ...offer.links] };
  }
  return out;
}

export function sortOffers(offers: readonly Offer[]): Offer[] {
  return [...offers].sort((a, b) => (a.price ?? Infinity) - (b.price ?? Infinity));
}
