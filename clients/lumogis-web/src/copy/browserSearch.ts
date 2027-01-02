// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1210, LUM-1211 — the words of Settings → Lumogis in your browser.

export const BROWSER_SEARCH_COPY = {
  what: {
    title: "What it does",
    lines: [
      "A panel in Chrome or Edge searches a marketplace in your own browser, where you are signed in.",
      "It opens a few offers, one after another, and the model at home reads each one.",
      "You get the offers that fit, with their price and link, and everything left out with the reason.",
      "You can also ask in a chat, on your phone too: \"check prices for a DJI drone on Marketplace\". The browser on your computer then searches Facebook Marketplace, eBay or Gumtree and the answer appears in the chat.",
    ],
  },
  sites: {
    title: "What the sites say about it",
    line: "Many sites, Facebook among them, forbid programs in their pages, also when you are signed in. A site can limit or block your account, and Lumogis can't prevent or undo that.",
  },
  setUp: {
    title: "Set it up",
    download: "Download the extension",
    downloadStep: "Download the extension and unpack the ZIP. Keep the folder, the browser uses it from there.",
    loadStep: (browser: "Chrome" | "Edge", address: string) =>
      `In ${browser}, open ${address}, turn on Developer mode, choose Load unpacked and pick the folder lumogis-browser.`,
    codeStep: "Press the Lumogis button next to the address bar. Make a connection code below and paste it into the panel.",
    chatStep:
      "To search from a chat, switch on Start searches from chat in the panel and search each site there once. Chrome or Edge has to be open and the computer awake, and your privacy level has to allow online lookups.",
    guide: "Read the guide",
  },
  unsupported: {
    title: "Set it up on a computer",
    line: "This needs Chrome or Edge on a computer. Here you can still see and disconnect your browsers. Once it is set up there, you can ask for a price check in a chat on this device.",
  },
  keys: {
    title: "Connected browsers",
    description:
      "A connection code lets the browser have offers read, take a search you asked for in a chat and write its offers into that answer. It can't read your chats, notes or documents. It stops working after a year, or when you disconnect it.",
    empty: "No browser is connected",
    emptyHelp: "Make a code for each computer, so you can disconnect one without the others.",
    nameLabel: "Browser name",
    namePlaceholder: "For example, Family laptop",
    create: "Make a connection code",
    created: "Your connection code",
    codeHint: "Paste this into the Lumogis panel.",
    revoke: "Disconnect",
    revokeHelp: "That browser can't search for you or have offers read any more. You can connect it again with a new code.",
    revoked: "Browser disconnected.",
    loading: "Loading your browsers…",
    neverUsed: "Never used",
    doing: { create: "make the code", revoke: "disconnect the browser", load: "load your browsers" },
  },
} as const;
