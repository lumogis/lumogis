// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// One run: ask home whether it can read, search, then read the offers one by one. Always returns a
// result with the reason it ended; offers read before the end are kept.

import { browserTab, End, Slow, type Ending, type RunTab, type TabDeps, DAY_LIMIT } from "./browserTab";
import { HomeError, type Home, type OfferRequest } from "./home";
import { judge, merge, sortOffers } from "./judge";
import { parsePrice } from "./money";
import { findOffers } from "./results";
import type { Card, Offer, OfferFields, PageText } from "./types";
import { wishForHome, type Wish } from "./wish";

export const UNREAD_IN_A_ROW = 3;
const SLOW_IN_A_ROW = 2;
const RETRY_AFTER_MAX_S = 120;
const TEXT_CHARS = 6000;
// The site itself shows only the beginning, behind a button the run never presses.
const FOLDED = /(see|read|show) more$|mehr (an)?(sehen|zeigen)$|mehr lesen$/im;
const DRAW_LIMIT_MS = 10_000;
const LOOK_EVERY_MS = 500;

export type RunDeps = TabDeps & { home: Home; locks: Pick<LockManager, "request"> };

export type Progress = { done: number; total: number; offers: Offer[]; leftOut: Offer[] };

export type RunResult = { ending: Ending; offers: Offer[]; leftOut: Offer[] };

export type RunInput = {
  wish: Wish;
  site: string;
  signal: AbortSignal;
  deps: RunDeps;
  onProgress?: (progress: Progress) => void;
};

function endingFor(error: HomeError): Ending {
  if (error.code === "disconnected" || error.code === "no_home_model" || error.code === "model_unavailable") return error.code;
  return "home_unreachable";
}

async function ask(tab: RunTab, home: Home, request: OfferRequest, signal: AbortSignal): Promise<OfferFields> {
  try {
    return await tab.orStop(home.readOffer(request, signal));
  } catch (error) {
    if (!(error instanceof HomeError) || error.code !== "rate_limited") throw error;
    await tab.sleep(Math.min(error.retryAfter, RETRY_AFTER_MAX_S) * 1000);
    return tab.orStop(home.readOffer(request, signal));
  }
}

async function pageText(tab: RunTab): Promise<PageText | null> {
  const page = (await tab.read("text", null)) as Partial<PageText & { address: string }> | null;
  if (!page || typeof page.address !== "string" || new URL(page.address).host !== tab.host()) throw new End("left_site");
  if (typeof page.title !== "string" || typeof page.text !== "string" || !page.text.trim()) return null;
  const cut = page.text.length > TEXT_CHARS || FOLDED.test(page.text);
  return { title: page.title.slice(0, 300), text: page.text.slice(0, TEXT_CHARS), cut };
}

/** "Loading" is no offer: a price, or some sentences. */
const usable = (page: PageText | null): boolean => !!page && (page.text.length >= 200 || parsePrice(page.text) !== null);

/** Some pages draw their offer after loading: look until the text is there and stays the same. */
async function drawnText(tab: RunTab): Promise<PageText | null> {
  let page: PageText | null = null;
  let last = "";
  for (let waited = 0; waited <= DRAW_LIMIT_MS; waited += LOOK_EVERY_MS) {
    page = await pageText(tab);
    const now = JSON.stringify(page);
    if (usable(page) && now === last) break;
    last = now;
    await tab.sleep(LOOK_EVERY_MS);
  }
  // A sign-in page or a check may have been drawn late too.
  await tab.inspect();
  return usable(page) ? page : null;
}

async function search({ wish, site, signal, deps, onProgress }: RunInput, out: RunResult): Promise<void> {
  const tab = browserTab(deps, site, signal);
  try {
    const status = await tab.orStop(deps.home.status(signal));
    if (status.api !== 1) throw new End("mismatch");
    if (status.model === null) throw new End("no_home_model");
    if ((await deps.counter.count(tab.countedAs)) >= DAY_LIMIT) throw new End("day_limit");

    const leave = (card: Card, reason: Offer["reason"], links = [card.address]): void => {
      out.leftOut.push({ title: card.title, priceText: card.priceText, price: null, links, reason, warnings: [] });
    };
    // No link to an address the run itself won't open.
    const { cards, distanceChecked } = await findOffers(tab, site, wish, (card) => leave(card, "refused", []));
    const fits: Offer[] = [];
    let unread = 0;
    let slow = 0;
    const couldNotRead = (card: Card): void => {
      leave(card, "unread");
      if (++unread >= UNREAD_IN_A_ROW) throw new End("model_unavailable");
    };
    for (const [index, card] of cards.entries()) {
      onProgress?.({ done: index, total: cards.length, offers: out.offers, leftOut: out.leftOut });
      try {
        const response = await tab.open(card.address);
        slow = 0;
        if (response === 404 || response === 410 || (await tab.wentElsewhere(card.address))) {
          leave(card, "gone");
          continue;
        }
        const page = await drawnText(tab);
        if (!page) {
          couldNotRead(card);
          continue;
        }
        const fields = await ask(tab, deps.home, { wish: wishForHome(wish), title: page.title, text: page.text }, signal);
        unread = 0;
        const offer = judge(card, page, fields, wish, distanceChecked);
        if (offer.reason) out.leftOut.push(offer);
        else {
          fits.push(offer);
          out.offers = sortOffers(merge(fits));
        }
      } catch (error) {
        if (error instanceof Slow) {
          if (++slow >= SLOW_IN_A_ROW) throw new End("blocked");
          leave(card, "not_loaded");
        } else if (error instanceof HomeError && error.code === "model_error") {
          couldNotRead(card);
        } else if (error instanceof End || error instanceof HomeError) {
          throw error;
        } else {
          leave(card, "not_loaded"); // the page changed under the script
        }
      }
    }
    onProgress?.({ done: cards.length, total: cards.length, offers: out.offers, leftOut: out.leftOut });
  } catch (error) {
    if (signal.aborted) out.ending = "stopped";
    else if (error instanceof End) out.ending = error.ending;
    else if (error instanceof HomeError) out.ending = endingFor(error);
    else out.ending = "not_loaded";
    // What happened stays in front of the member, to see or solve by hand.
    if (["sign_in", "robot_check", "blocked"].includes(out.ending)) await tab.show();
  }
}

export async function runSearch(input: RunInput): Promise<RunResult> {
  const out: RunResult = { ending: "done", offers: [], leftOut: [] };
  // One run at a time in the whole browser.
  await input.deps.locks.request("lumogis-search", { ifAvailable: true }, async (lock) => {
    if (lock) await search(input, out);
    else out.ending = "busy";
  });
  return out;
}
