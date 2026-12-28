// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-978 — the words of "send things to Lumogis from a phone or browser" (Settings → Phone app).

import type { Rich, Steps } from "./install";

export const SHARE_COPY = {
  iphone: {
    title: "Share from an iPhone or iPad",
    description:
      "A Shortcut puts Lumogis in the share menu of every app, for links, text and photos. Siri and the Action button can start it too.",
    steps: [
      ["Open this page on the iPhone and ", { b: "create a phone key" }, " below."],
      ["Follow the guide to add the Shortcut. It asks for the address and the key once."],
      ["In any app, tap ", { b: "Share" }, ", then ", { b: "Save to Lumogis" }, "."],
    ] as Steps,
    guide: "How to add the Shortcut",
  },
  keys: {
    title: "Phone keys",
    description:
      "A phone key can only save new notes and photos to your account. It can't read anything. It stops working after a year, or when you revoke it.",
    empty: "No phone keys yet",
    emptyHelp: "Create one for each phone, so you can revoke a lost phone without the others.",
    nameLabel: "Phone key name",
    namePlaceholder: "For example, My iPhone",
    create: "Create a phone key",
    created: "Your new phone key",
    addressLabel: "Lumogis address",
    neverUsed: "Never used",
    revokeHelp: "The phone using this key can't save to Lumogis any more. You can create a new key later.",
  },
  android: {
    title: "Share from an Android phone",
    line: [
      "Install Lumogis on the phone. Then share a link, text or photos from any app and pick ",
      { b: "Lumogis" },
      ". Lumogis asks before it saves. Without a connection, it waits on the phone until you open Lumogis again.",
    ] as Rich,
    update: "Installed Lumogis before photo sharing was added? Chrome updates it by itself within a few days, or remove it and install it again.",
  },
  browser: {
    title: "Save from your computer's browser",
    description: "A bookmark that offers the page's link, its title and any text you selected as a new note.",
    button: "Save to Lumogis",
    drag: ["Drag this button to your bookmarks bar. Then click it on any page."] as Rich,
    clicked: "Drag the button to your bookmarks bar instead of clicking it here.",
    guide: "Steps for Chrome, Edge, Firefox and Safari",
  },
} as const;
