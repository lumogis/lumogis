// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — pins every word of the install surfaces: a wording change must change this test.

import { describe, expect, it } from "vitest";

import { INSTALL_COPY } from "../../src/copy/install";

describe("INSTALL_COPY", () => {
  it("is exactly the agreed table", () => {
    const { inviteCaption, qrLabel, ...rest } = INSTALL_COPY;
    expect(rest).toEqual({
      pageSection: "Use Lumogis on your phone",
      tourLabel: "Use Lumogis on your phone",
      scanLine: "Scan this with your phone's camera, then add Lumogis to its Home Screen.",
      secureFallback: "If your phone can't open it, use the home network address.",
      usePlainSwitch: "Use the home network address instead",
      useDifferentAddress: "Use a different address",
      pinnedHedge: "If your phone opens this address but can't sign in, see the remote access guide.",
      hostIsNameLine:
        "Some phones can't open a name like this one. If yours can't, use this computer's network address, such as 192.168.1.20.",
      tourNoAddress:
        'A phone can\'t open "localhost". The Phone app page helps you find this computer\'s network address and shows a code to scan.',
      findAddressButton: "Find my computer's address — this finishes the tour",
      finding: "Finding the best address for your phone…",
      installButton: "Install Lumogis",
      menuInstall: "Install Lumogis",
      menuPhone: "Use on your phone",
      otherSteps: "Use your browser's menu to add Lumogis to your Home Screen.",
      openSecure: "Open the secure address",
      signInAgain: "You'll sign in again there.",
      androidPlainShortcut: [
        "Chrome can add a shortcut from its ⋮ menu (",
        { b: "Add to Home screen" },
        "), but it opens in Chrome. The full app, with notifications and offline use, needs the secure address.",
      ],
      installedHere: "Lumogis is installed on this device.",
      httpsLine: "Phones, the microphone and notifications need a secure address.",
      homeAddressLink: ["You can turn one on in ", { b: "Settings → Home address" }, "."],
      remoteAccessLink: "How remote access works",
      formLabel: "Your computer's network address",
      save: "Save",
      forget: "Forget this address",
      invalidAddress:
        "Enter this computer's home network address, like 192.168.1.20 or http://192.168.1.20:8080.",
      howToFind: "Not sure what it is?",
      howToFindLink: "How to find this computer's address",
      detecting: "Looking for this computer's address…",
      detectFailed: "Lumogis couldn't find this computer's address. Type it here.",
      detectAgain: "Look again",
      ios: {
        safari: [
          ["Tap ", { b: "Share" }, "."],
          ["Tap ", { b: "Add to Home Screen" }, ". Scroll down the menu if you don't see it."],
          ["Tap ", { b: "Add" }, "."],
        ],
        chromeEdge: [
          ["Tap ", { b: "Share" }, " in the address bar, or in the ⋯ menu."],
          ["Tap ", { b: "Add to Home Screen" }, "."],
          ["Tap ", { b: "Add" }, "."],
        ],
        other: [
          "Use your browser's Share menu and choose ",
          { b: "Add to Home Screen" },
          ", or open this page in Safari.",
        ],
      },
      appSignIn: "Open Lumogis from your Home Screen and sign in once more there.",
      sheetTitle: "Add Lumogis to your Home Screen",
      sheetLine: "It opens full screen, like any other app.",
      orAddThis: "Or add this address",
      sheetPlainLine: "Notifications and offline use need the secure address.",
      notNow: "Not now",
      dontShowAgain: "Don't show again",
      alreadyAdded: "Already added it? Tap Don't show again.",
      inviteShowQr: "Show QR code",
      inviteHideQr: "Hide QR code",
      inviteQrLabel: "QR code for the invite link",
      qrTooLong: "This address is too long for a QR code.",
      qrLoading: "Loading the code…",
      qrUnavailable: "The code couldn't be shown. Reload the page to try again.",
    });
    expect(inviteCaption("http://192.168.1.50")).toBe("Scan with the new member's phone. It opens http://192.168.1.50.");
    expect(qrLabel("http://192.168.1.50")).toBe("QR code for http://192.168.1.50");
  });

  it("the handoff button says it finishes the tour (the TourStepBodies convention)", () => {
    expect(INSTALL_COPY.findAddressButton.endsWith("— this finishes the tour")).toBe(true);
  });
});
