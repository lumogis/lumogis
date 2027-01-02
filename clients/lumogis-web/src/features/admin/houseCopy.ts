// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The words on Settings → Apps → Home Assistant (LUM-908). The server picks the verdict
// text; these are the page's own sentences.

import type { HomeAssistantSpeech } from "../../api/house";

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
  "Cameras Lumogis may not read. Anything in Home Assistant whose name starts with an excluded camera's name is hidden too, except doors, windows and locks; other things, such as a motion sensor with a different name in the same place, are not.";

export const ANSWERS_NOTE =
  "Answers stay in the chat they were given in, like any answer. Under Auto, what Lumogis reads here stays on this computer; if a member picks a named online model themselves, the answer is written there.";

export const SPEECH_TITLE = "Talk";
export const SPEECH_SWITCH_LABEL = "Talk uses Home Assistant's speech recognition";
export const SPEECH_HELP =
  "Off: Lumogis's own speech model understands you. On: Talk uses the speech recognition of your Home Assistant voice assistant, if it runs at home. Your recording goes to Home Assistant and only text comes back. Lumogis can't see whether that engine passes recordings on to an online service. If Home Assistant doesn't answer, Lumogis's own model takes over. If your assistants understand you better than Talk does, switch it on; if Talk stops understanding you, switch it off.";

const SPEECH_STATES = {
  none: "None of your Home Assistant assistants has speech recognition Lumogis can use.",
  online_only: "Your assistants use an online service, so Lumogis doesn't send recordings there.",
  remote: "Your Home Assistant address isn't on your home network, so Lumogis doesn't send recordings there.",
  stt_off: "Speech-to-text is off on this Lumogis server.",
  unreadable: "Lumogis couldn't read your Home Assistant assistants.",
  paused: "Home Assistant didn't answer just now. Lumogis's own model is used.",
} as const;

function languageName(code: string): string {
  try {
    return new Intl.DisplayNames(["en"], { type: "language" }).of(code) ?? code;
  } catch {
    return code; // not a tag the browser accepts
  }
}

/** The one status line under the switch; `null` when there is nothing to say. */
export function speechStatus(speech: HomeAssistantSpeech): string | null {
  if (speech.state === null) return null;
  if (speech.state === "other_language") {
    return `Your assistant “${speech.assistant}” listens in ${languageName(speech.language ?? "")}, but speech-to-text on this Lumogis server is set to another language. Lumogis's own model is used.`;
  }
  if (speech.state !== "ready") return SPEECH_STATES[speech.state];
  return speech.enabled
    ? `Uses the recognition of your assistant “${speech.assistant}”, in ${languageName(speech.language ?? "")}.`
    : `Available: the recognition of your assistant “${speech.assistant}”.`;
}

export const CERT_DIALOG_TITLE = "Trust this certificate?";
export const CERT_DIALOG_BODY =
  "This camera server uses its own certificate. Check that the fingerprint below is the one your Frigate shows, then confirm. Lumogis will then only talk to a server that presents exactly this certificate.";

export const NEW_CERT_DIALOG_TITLE = "Trust the new certificate?";
export const NEW_CERT_DIALOG_BODY =
  "This certificate is different from the one you confirmed before. That is expected after Frigate was updated or set up again. If nothing changed there, cancel. Another device could be answering in its place. Otherwise, check that the new fingerprint is the one your Frigate shows, then confirm.";
export const OLD_CERT_LABEL = "Confirmed before";
export const NEW_CERT_LABEL = "New certificate";

export const CERT_CHANGED_NOTE =
  "The camera server's certificate has expired or no longer matches the one you confirmed. Run Test to see which.";

export function unknownCameraWarning(name: string): string {
  return `No camera called “${name}” on Frigate — this exclusion hides nothing.`;
}

export function excludedSummary(excluded: number, readable: number): string {
  return `${excluded} camera${excluded === 1 ? "" : "s"} excluded, ${readable} readable.`;
}
