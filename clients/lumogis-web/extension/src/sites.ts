// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The sites with a recipe, and which addresses may be opened as an offer. Addresses come only from
// here: a recipe's search address, or a link that passes `isOfferAddress`.

export type Recipe = {
  name: string;
  matches: (host: string) => boolean;
  start: (host: string) => string;
  searchAddress?: (host: string, words: string, maxPrice: number | null) => string;
  offerPath: RegExp;
  /** The result pages of a site without a search address, where the run types its search. */
  resultsPath?: RegExp;
  /** What every offer of this site has to be warned of. */
  warning?: "frame_unread";
};

export const EBAY_HOSTS: readonly string[] = [
  "www.ebay.com.au", "www.ebay.com", "www.ebay.co.uk", "www.ebay.de", "www.ebay.ca", "www.ebay.ie",
  "www.ebay.at", "www.ebay.ch", "www.ebay.fr", "www.ebay.it", "www.ebay.es", "www.ebay.nl",
];
export const FACEBOOK_HOST = "www.facebook.com";
export const GUMTREE_HOST = "www.gumtree.com.au";

function query(address: string, fields: Array<[string, string | null]>): string {
  const url = new URL(address);
  for (const [name, value] of fields) if (value !== null) url.searchParams.set(name, value);
  return url.href;
}

const whole = (price: number | null): string | null => (price === null ? null : String(Math.ceil(price)));

export const RECIPES: readonly Recipe[] = [
  {
    name: "Facebook Marketplace",
    matches: (host) => host === FACEBOOK_HOST,
    start: (host) => `https://${host}/marketplace/`,
    searchAddress: (host, words, maxPrice) =>
      query(`https://${host}/marketplace/search/`, [["query", words], ["maxPrice", whole(maxPrice)]]),
    offerPath: /^\/marketplace\/item\/\d+/,
  },
  {
    name: "eBay",
    matches: (host) => EBAY_HOSTS.includes(host),
    start: (host) => `https://${host}/`,
    searchAddress: (host, words, maxPrice) =>
      // Fixed prices only: an auction's price isn't what the buyer will pay.
      query(`https://${host}/sch/i.html`, [["_nkw", words], ["_udhi", whole(maxPrice)], ["LH_BIN", "1"]]),
    offerPath: /^\/itm\/(?:[^/]+\/)?\d+/,
    // The seller's description sits in a frame from another site.
    warning: "frame_unread",
  },
  {
    name: "Gumtree",
    matches: (host) => host === GUMTREE_HOST,
    start: (host) => `https://${host}/`,
    offerPath: /^\/s-ad\//,
    // For example /s-drone/k0 or /s-cars/toyota/k0c18320. From general knowledge, not tried on the real site.
    resultsPath: /^\/s-(?!ad\/)(?:[^/]*\/)+k\d+(?:[clr]\d+)*$/,
  },
];

export function recipeFor(host: string): Recipe | undefined {
  return RECIPES.find((r) => r.matches(host));
}

export const bareHost = (host: string): string => host.replace(/^www\./, "");

/** The hosts one site may answer under: a recipe's own, or a typed one with and without "www.". */
export function siteHosts(host: string): string[] {
  if (recipeFor(host)) return [host];
  return [host, host.startsWith("www.") ? bareHost(host) : `www.${host}`];
}

export function siteName(host: string): string {
  return recipeFor(host)?.name ?? host;
}

// Not "order": offer links often carry it to say how the list was sorted.
export const DENY_WORDS: ReadonlySet<string> = new Set(
  ("logout signout login signin delete remove buy checkout cart basket pay bid message contact follow save report " +
    "watch watchlist wishlist add subscribe abmelden anmelden kaufen warenkorb merken melden löschen nachricht " +
    "unsubscribe reserve reservieren").split(" "),
);

function decoded(part: string): string {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
}

/** `pattern` is the recipe's offer path, or null for a site without a recipe (stricter words). */
export function isOfferAddress(address: unknown, host: string, pattern: RegExp | null): address is string {
  if (typeof address !== "string" || address.length > 2000) return false;
  let url: URL;
  try {
    url = new URL(address);
  } catch {
    return false;
  }
  if (url.protocol !== "https:" || url.host !== host || url.username || url.password) return false;
  if (pattern && !pattern.test(url.pathname)) return false;
  const parts = url.pathname.split("/").map(decoded);
  const query = [...url.searchParams].flat();
  const words = [...parts, ...query];
  if (!pattern) {
    // A path part with digits is mostly a title with its number; its words say nothing.
    words.push(...parts.filter((p) => !/\d/.test(p)).map((p) => p.split(/[-_.]/)[0]));
    words.push(...query.flatMap((p) => p.split(/[-_.]/)));
  }
  return !words.some((word) => DENY_WORDS.has(word.toLowerCase()));
}
