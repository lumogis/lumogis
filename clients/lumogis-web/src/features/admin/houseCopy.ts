// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The words on Settings → Apps → Home Assistant (LUM-908). The server picks the verdict
// text; these are the page's own sentences.

export const HA_INTRO =
  "Lumogis can read your Home Assistant to answer questions such as “what happened overnight?” or “is the garage open?”. In chat it only reads. At a speaker you set up, it can also operate ordinary devices, such as lights, heating and blinds.";

export const HA_TOKEN_HELP =
  "Make a separate Home Assistant user who is not an administrator, and paste a long-lived access token from that user's profile. Lumogis sees what that user sees.";

export const HA_ADMIN_TOKEN_WARNING =
  "This token belongs to a Home Assistant administrator. Use a dedicated non-admin user.";

export const FRIGATE_INTRO =
  "Add Frigate as well and Lumogis can say who was at the door. It reads the list of detections (a person, a car) and never the pictures.";

export const FRIGATE_NO_SIGN_IN_WARNING =
  "No username is set, so anyone on your home network can see these cameras. That is how Frigate on port 5000 works; sign-in is safer.";

export const EXCLUDED_HELP =
  "Cameras Lumogis may not read. Anything in Home Assistant whose name starts with an excluded camera's name is hidden too; other things, such as a motion sensor with a different name in the same place, are not.";

export const ANSWERS_NOTE =
  "Answers stay in the chat they were given in, like any answer. Under Auto, what Lumogis reads here stays on this computer; if a member picks a named online model themselves, the answer is written there.";

export const CERT_DIALOG_TITLE = "Trust this certificate?";
export const CERT_DIALOG_BODY =
  "This camera server uses its own certificate. Check that the fingerprint below is the one your Frigate shows, then confirm. Lumogis will then only talk to a server that presents exactly this certificate.";

export const CERT_CHANGED_NOTE =
  "The camera server's certificate no longer matches the one you confirmed. Run Test, check the fingerprint, and confirm it again if you expected the change.";

export function unknownCameraWarning(name: string): string {
  return `No camera called “${name}” on Frigate — this exclusion hides nothing.`;
}

export function excludedSummary(excluded: number, readable: number): string {
  return `${excluded} camera${excluded === 1 ? "" : "s"} excluded, ${readable} readable.`;
}
