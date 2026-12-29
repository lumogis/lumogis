// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Every sentence the panel shows.

import type { Ending } from "./browserTab";
import type { Reason, Warning } from "./judge";

export const COPY = {
  connectTitle: "Connect to your Lumogis",
  connectHelp: "In Lumogis, open Settings, then Lumogis in your browser, and make a connection code.",
  codeLabel: "Connection code",
  connect: "Connect",
  connecting: "Connecting…",
  badCode: "That isn't a connection code from Lumogis. Copy the whole code and try again.",
  codeRefused: "Lumogis didn't accept this code. Try again in a minute, or make a new one in Settings.",
  needsPermission: "Lumogis can only connect when Chrome allows the address of your home.",
  disconnect: "Disconnect",
  untested: "This model hasn't been tested for reading offers. Check each one.",
  loading: "Loading…",

  askTitle: "What are you looking for?",
  words: "Search for",
  maxPrice: "Highest price (optional)",
  distance: "Distance in km (optional)",
  must: "What it has to be (optional)",
  mustPlaceholder: "For example: works, for a person 1.80 m tall",
  where: "Where",
  anotherSite: "Another site",
  anotherSiteAddress: "Address of the site",
  ebayCountry: "eBay website",
  search: "Search",
  remove: "Remove",
  removeSite: (name: string) => `Remove ${name}`,
  wordsMissing: "Say what to search for.",
  badNumber: "Price and distance must be numbers above zero.",
  siteNeedsHttps: "Only secure sites (https) can be searched.",
  siteNotAnAddress: "That isn't the address of a website.",
  siteIsHome: "That is your own Lumogis, not a site to search.",
  siteRefused: "Chrome didn't allow this site, so nothing was searched.",

  warnTitle: "Before you search here",
  warnKnown: (name: string) => `${name} doesn't want programs in its pages.`,
  warnKnownRest:
    "Its rules forbid automatic searching without permission, also when you are signed in. It can limit or block your account. Lumogis can't prevent or undo that. If this account matters to you, search by hand.",
  warnOther: (host: string) =>
    `Many sites forbid automatic searching in their rules. ${host} may limit or block your account.`,
  warnGo: "Search here anyway",
  warnNot: "Not now",

  runningTitle: "Searching",
  starting: "Opening the site…",
  reading: (n: number, total: number) => `Reading offer ${n} of ${total}`,
  takes: "This takes a few minutes. Keep this panel open.",
  stop: "Stop",

  fromChat: "Start searches from chat",
  fromChatHelp:
    "Then you can ask for a price check in a Lumogis chat, also on your phone. It works for Facebook Marketplace, eBay and Gumtree, each after you have searched it here once. Chrome or Edge has to be open and the computer awake; best leave the screen unlocked.",

  resultTitle: "Result",
  fits: (n: number) => (n === 1 ? "1 offer fits" : `${n} offers fit`),
  noneFit: "No offer fits.",
  leftOut: (n: number) => `Left out (${n})`,
  open: "Open offer",
  openOther: "Also here",
  newSearch: "New search",
};

export const ENDINGS: Record<Ending, string> = {
  done: "Done.",
  stopped: "Stopped.",
  sign_in: "The site asks you to sign in, so Lumogis stopped. Sign in yourself in that tab, then search again.",
  robot_check: "The site wants to check that you're a person, so Lumogis stopped. You can solve it in that tab, then search again.",
  blocked: "The site refused the page, or the internet connection was lost, so Lumogis stopped. If you are online, leave this site alone for a while.",
  left_site: "The tab left this site, so Lumogis stopped.",
  left_page: "The tab went to another page, so Lumogis stopped.",
  tab_closed: "The tab was closed, so Lumogis stopped.",
  no_search_field: "Lumogis couldn't find this site's search box.",
  no_offers: "Lumogis found no offers on this site.",
  day_limit: "That's 100 pages on this site today. Try again tomorrow.",
  not_loaded: "The page didn't load.",
  home_unreachable: "Lumogis at home doesn't answer.",
  disconnected:
    "Lumogis didn't accept this browser. Try again in a minute. If it was disconnected in Settings, press Disconnect and make a new code.",
  model_unavailable: "Lumogis couldn't read the offers.",
  no_home_model: "This Lumogis has no model at home that can read offers, or it isn't answering.",
  mismatch: "This extension and your Lumogis don't fit together. Download it again in Settings.",
  busy: "A search is already running.",
};

export const REASONS: Record<Reason, string> = {
  sold: "Already sold or reserved",
  wanted: "Someone looking to buy",
  rental: "For rent",
  parts_only: "For parts only",
  broken: "Doesn't work",
  too_expensive: "Above your highest price",
  no_fit: "Not what you asked for",
  pay_elsewhere: "Asks for a gift card, deposit or payment elsewhere",
  aimed_at_assistants: "Holds text aimed at assistants",
  unread: "Lumogis couldn't read this one",
  not_loaded: "The page didn't load",
  gone: "This offer is gone",
  refused: "Lumogis doesn't open an address like this",
};

export const WARNINGS: Record<Warning, string> = {
  higher_total: "The text names a higher total than the price at the top",
  small_repair: "Needs a small repair",
  works_not_said: "The text doesn't say whether it works",
  no_price: "No price found",
  place_not_checked: "The place isn't checked",
  long_text: "Long text, perhaps not read to the end",
  frame_unread: "The seller's own description wasn't read",
};
