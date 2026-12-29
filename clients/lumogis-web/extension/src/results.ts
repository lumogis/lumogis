// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Getting the list of offers: the search, the filters and the cards of the results page.

import { End, type RunTab } from "./browserTab";
import { isOfferAddress, recipeFor } from "./sites";
import type { Card } from "./types";
import type { Wish } from "./wish";

export const OFFERS_PER_RUN = 12;
const SCROLLS = 3;
const SEARCH_LIMIT_MS = 15_000;
const FILTER_LIMIT_MS = 10_000;
const SETTLE_LIMIT_MS = 5_000;
const LOOK_EVERY_MS = 500;

/** The offers on the page, each address checked again: the page decides what the script returns. */
async function cardsOn(tab: RunTab, host: string, refused?: Map<string, Card>): Promise<Card[]> {
  const pattern = recipeFor(host)?.offerPath ?? null;
  const found = await tab.read("offers", pattern?.source ?? null);
  if (found === null) throw new End("left_site");
  const cards = new Map<string, Card>();
  for (const card of Array.isArray(found) ? (found as Partial<Card>[]) : []) {
    if (typeof card?.address !== "string" || typeof card.title !== "string" || typeof card.priceText !== "string") continue;
    const clean = { address: card.address, title: card.title.slice(0, 300), priceText: card.priceText.slice(0, 100) };
    if (isOfferAddress(card.address, host, pattern)) cards.set(card.address, clean);
    else if (clean.address.startsWith(`https://${host}/`)) refused?.set(clean.address, clean);
  }
  return [...cards.values()];
}

type Look = { address: string; cards: string[] };

/** The address and the offers as they are now; null while the page is between two documents. */
async function look(tab: RunTab, host: string): Promise<Look | null> {
  const url = await tab.address();
  if (!url.loaded) return null;
  try {
    await tab.inspect();
    return { address: url.href, cards: (await cardsOn(tab, host)).map((c) => c.address).sort() };
  } catch (error) {
    if (error instanceof End) throw error;
    return null;
  }
}

const list = (cards: string[]): string => cards.join("\n");

/** Looks until two looks in a row are the same, or the time is up. */
async function steady(tab: RunTab, host: string, limit = SETTLE_LIMIT_MS, needCards = false): Promise<Look> {
  let last: Look | null = null;
  for (let waited = 0; waited < limit; waited += LOOK_EVERY_MS) {
    const now = await look(tab, host);
    const same = now && last && now.address === last.address && list(now.cards) === list(last.cards);
    if (same && (!needCards || now.cards.length)) return now;
    last = now;
    await tab.sleep(LOOK_EVERY_MS);
  }
  return last ?? { address: (await tab.address()).href, cards: [] };
}

/**
 * Waits for the page to change after the search or a filter was sent: another address, or `news`
 * among the offers. Without another address the offers have to be the same on two looks.
 */
async function changed(tab: RunTab, host: string, before: Look, limit: number, news: (cards: string[]) => boolean): Promise<boolean> {
  let moved = false;
  let last = "";
  for (let waited = 0; waited < limit; waited += LOOK_EVERY_MS) {
    await tab.sleep(LOOK_EVERY_MS);
    const now = await look(tab, host);
    if (!now) continue;
    moved = now.address !== before.address;
    const cards = list(now.cards);
    if (now.cards.length && (moved ? cards !== list(before.cards) : news(now.cards) && cards === last)) return true;
    last = cards;
  }
  return moved;
}

/** Returns the host the site answered under. */
async function openResults(tab: RunTab, site: string, wish: Wish): Promise<string> {
  const recipe = recipeFor(site);
  if (recipe?.searchAddress) {
    await tab.open(recipe.searchAddress(site, wish.words.trim(), wish.maxPrice));
    // Some result pages draw their offers, and settle their address, after loading.
    tab.waitingForPage();
    await steady(tab, site, SEARCH_LIMIT_MS, true);
    await tab.settleHere();
    return site;
  }
  await tab.open(recipe?.start(site) ?? `https://${site}/`);
  const host = tab.host();
  const before = await steady(tab, host);
  await tab.beforeOpening();
  const sent = await tab.fill("search", wish.words.trim());
  if (sent !== "submitted" && sent !== "lost") throw new End("no_search_field");
  await tab.countOpening();
  const other = (cards: string[]): boolean => list(cards) !== list(before.cards);
  if (!(await changed(tab, host, before, SEARCH_LIMIT_MS, other))) throw new End("no_offers");
  await steady(tab, host);
  await tab.settleHere();
  return host;
}

async function applyFilter(tab: RunTab, host: string, kind: "max_price" | "distance", value: number): Promise<boolean> {
  const before = await steady(tab, host);
  await tab.beforeOpening();
  const done = await tab.fill(kind, String(Math.ceil(value)));
  if (done !== "set" && done !== "wider" && done !== "lost") return false;
  await tab.countOpening();
  // A filter only takes offers away: more of them alone says nothing.
  const fewer = (cards: string[]): boolean => before.cards.some((c) => !cards.includes(c));
  const applied = await changed(tab, host, before, FILTER_LIMIT_MS, fewer);
  await steady(tab, host);
  await tab.inspect();
  await tab.settleHere();
  // Only an answer of "set" says that the filter is what was asked for.
  return applied && done === "set";
}

/** `refuse` is told of each offer on the results page whose address the run won't open. */
export async function findOffers(
  tab: RunTab,
  site: string,
  wish: Wish,
  refuse: (card: Card) => void,
): Promise<{ cards: Card[]; distanceChecked: boolean }> {
  const host = await openResults(tab, site, wish);
  // A recipe's search address already holds the highest price.
  if (wish.maxPrice !== null && !recipeFor(host)?.searchAddress) await applyFilter(tab, host, "max_price", wish.maxPrice);
  const distanceChecked = wish.distanceKm !== null && (await applyFilter(tab, host, "distance", wish.distanceKm));

  const cards = new Map<string, Card>();
  const refused = new Map<string, Card>();
  const collect = async (): Promise<boolean> => {
    const before = cards.size;
    for (const card of await cardsOn(tab, host, refused)) if (!cards.has(card.address)) cards.set(card.address, card);
    return cards.size > before;
  };
  await tab.keepAsResults();
  await collect();
  for (let i = 0; i < SCROLLS && cards.size && cards.size < OFFERS_PER_RUN; i++) {
    await tab.scroll();
    await tab.sleep(1000);
    if (!(await collect())) break;
  }
  refused.forEach(refuse);
  if (!cards.size) throw new End("no_offers");
  return { cards: [...cards.values()].slice(0, OFFERS_PER_RUN), distanceChecked };
}
