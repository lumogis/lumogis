// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// A search asked for in a Lumogis chat: asks home whether one waits, checks it, runs it with the
// same `runSearch` as the panel and sends the offers back. Everything from Chrome is passed in.
// What Core sends is not trusted: a site of the fixed list the member allowed and was warned
// about, words and a price. The address comes from the extension's own recipes.

import { HomeError, type SearchHome, type SearchResult, type TakenSearch } from "./home";
import { runSearch, type RunDeps, type RunResult } from "./run";
import { EBAY_HOSTS, FACEBOOK_HOST, GUMTREE_HOST } from "./sites";
import { defaultEbay } from "./views/siteChoice";
import { WORDS_MAX, type Wish } from "./wish";

export type ChatSite = TakenSearch["site"];

const SITE_HOSTS: Record<ChatSite, readonly string[]> = { facebook: [FACEBOOK_HOST], ebay: EBAY_HOSTS, gumtree: [GUMTREE_HOST] };
const ALIVE_EVERY_MS = 10_000;
const AWAKE_EVERY_MS = 20_000;
const SEND_AGAIN_AFTER_MS = [5000, 15_000, 45_000];
const LINKS_SENT = 5;
const CHARS_SENT = 300;
const PRICE_MAX = 1e9;

export type FromChatDeps = {
  switchedOn: () => Promise<boolean>;
  /** Some search of this browser, the panel's too, holds the run's lock. */
  searching: () => Promise<boolean>;
  /** The hosts Chrome allows, and those whose warning the member accepted. */
  sites: () => Promise<{ allowed: string[]; told: string[] }>;
  language: string;
  home: SearchHome;
  /** What a run on `host` uses; it opens its own window. */
  runDeps: (host: string) => RunDeps;
  /** Forgets the run's window, and closes it when `close`. */
  endWindow: (close: boolean) => Promise<void>;
  /** Closes the window a run left behind that never ended. */
  closeLeftWindow: () => Promise<void>;
  /** Calls `stop` when the switch goes off or the connection goes. Returns how to stop listening. */
  onSwitchedOff: (stop: () => void) => () => void;
  /** A small call to Chrome, so that it keeps the worker. */
  keepAwake: () => void;
};

/** A search of this worker is under way, from taking it until its result is sent. */
let ownSearch = false;

/** The host to search for each site that may be asked for. */
function usableHosts({ allowed, told }: { allowed: string[]; told: string[] }, language: string): Map<string, string> {
  const hosts = new Map<string, string>();
  for (const [site, known] of Object.entries(SITE_HOSTS)) {
    const usable = known.filter((host) => allowed.includes(host) && told.includes(host));
    const own = defaultEbay(language);
    if (usable.length) hosts.set(site, site === "ebay" && usable.includes(own) ? own : usable[0]!);
  }
  return hosts;
}

function checked(search: TakenSearch, hosts: Map<string, string>): { host: string; wish: Wish } | null {
  const host = hosts.get(search.site);
  const words = typeof search.words === "string" ? search.words.replace(/\p{Cc}+/gu, " ").trim() : "";
  const price: unknown = search.max_price;
  const fits = price === null || (typeof price === "number" && Number.isFinite(price) && price > 0);
  if (!host || !words || [...words].length > WORDS_MAX || !fits) return null;
  return { host, wish: { words, maxPrice: price as number | null, distanceKm: null, must: "" } };
}

/** Cut by characters, as Core counts them, leaving no half of one behind. */
const cut = (text: string): string => [...text].slice(0, CHARS_SENT).join("").replace(/\p{Surrogate}/gu, "");

function resultFor({ ending, offers, leftOut }: RunResult): SearchResult {
  const left: Record<string, number> = {};
  for (const { reason } of leftOut) if (reason) left[reason] = Math.min((left[reason] ?? 0) + 1, 1000);
  return {
    ending,
    offers: offers.slice(0, 12).map((o) => ({
      title: cut(o.title),
      price_text: cut(o.priceText),
      price: o.price !== null && o.price >= 0 && o.price <= PRICE_MAX ? o.price : null,
      links: o.links.slice(0, LINKS_SENT),
      warnings: o.warnings,
    })),
    left_out: left,
  };
}

async function send(home: SearchHome, id: string, result: SearchResult): Promise<void> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await home.result(id, result);
    } catch (error) {
      // 404: Core has ended this search already.
      if ((error instanceof HomeError && error.code === "gone") || attempt >= SEND_AGAIN_AFTER_MS.length) return;
      await new Promise((resolve) => setTimeout(resolve, SEND_AGAIN_AFTER_MS[attempt]));
    }
  }
}

async function carryOut(deps: FromChatDeps, search: TakenSearch, hosts: Map<string, string>): Promise<void> {
  const controller = new AbortController();
  const stop = (): void => controller.abort();
  let done = 0;
  let total = 0;
  const unlisten = deps.onSwitchedOff(stop);
  const alive = setInterval(() => {
    // A sign of life that fails is left out; the next one follows.
    void deps.home.alive(search.id, done, total).then((goOn) => goOn || stop(), () => {});
  }, ALIVE_EVERY_MS);
  const awake = setInterval(deps.keepAwake, AWAKE_EVERY_MS);
  try {
    // It may have gone off between asking and listening.
    if (!(await deps.switchedOn())) stop();
    const wanted = checked(search, hosts);
    let result: SearchResult = { ending: "mismatch", offers: [], left_out: {} };
    if (wanted) {
      const run = await runSearch({
        wish: wanted.wish,
        site: wanted.host,
        signal: controller.signal,
        deps: deps.runDeps(wanted.host),
        onProgress: (p) => ({ done, total } = p),
      });
      // After any other ending the window stays, for the member to look at.
      await deps.endWindow(run.ending === "done" || run.ending === "stopped");
      result = resultFor(run);
    }
    await send(deps.home, search.id, result);
  } finally {
    clearInterval(alive);
    clearInterval(awake);
    unlisten();
  }
}

/** Called by the alarm. */
export async function askHome(deps: FromChatDeps): Promise<void> {
  if (!(await deps.switchedOn())) return;
  const hosts = usableHosts(await deps.sites(), deps.language);
  const busy = ownSearch || (await deps.searching());
  if (!busy) await deps.closeLeftWindow();
  // Asked even with no usable site, so that Lumogis can say that the site isn't allowed yet.
  // Home not there, or refusing this browser: the next alarm asks again.
  const search = await deps.home.take([...hosts.keys()] as ChatSite[], busy).catch(() => null);
  // The id goes into an address.
  if (!search || busy || !/^[0-9a-f-]{36}$/i.test(search.id)) return;
  ownSearch = true;
  try {
    await carryOut(deps, search, hosts);
  } finally {
    ownSearch = false;
  }
}
