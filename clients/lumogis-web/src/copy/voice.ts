// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1042 — the words of voice mode ("Talk"). One place, so the vocabulary test judges them.

export const TALK_LABEL = "Talk";
export const TALK_ARIA_LABEL = "Talk with Lumogis";
export const VOICE_SHEET_TITLE = "Talk with Lumogis";

export const VOICE_STATUS = {
  starting: "Getting the microphone…",
  listening: "Listening…",
  transcribing: "Getting your words…",
  thinking: "Thinking…",
  speaking: "Speaking… tap to interrupt",
  error: "Something went wrong.",
} as const;

export const VOICE_END = "End";
export const VOICE_INTERRUPT = "Interrupt";
export const VOICE_TRY_AGAIN = "Try again";
export const VOICE_HEARD_LABEL = "You said";
export const VOICE_ANSWER_LABEL = "Lumogis";

/** The queue is in text mode: nothing can speak on this device. */
export const VOICE_TEXT_ONLY = "Answers are shown, not spoken, on this device.";
export const VOICE_TAP_NOTICE = "Tap to interrupt. Lumogis was hearing itself on this device.";
export const VOICE_WEB_ON = "Searching the web is on for this chat.";
export const VOICE_WEB_SWITCH = "Search the web";

// What a voice send says when `sendTurn` returns before it has anything to show.
export const VOICE_OFFLINE = "You're offline. Talk again when you're back online.";
export const VOICE_BUSY = "Lumogis is still answering. Talk again when it has finished.";
export const VOICE_CANNOT_SEND = "This chat can't take a question right now.";
export const VOICE_SEND_FAILED_COPY = "Lumogis couldn't answer that. Try again.";

export const VOICE_UNAVAILABLE = "Talk is not available in this browser.";
export const VOICE_RUNAWAY = "Voice mode stopped because it kept interrupting itself.";
export const VOICE_MIC_PAUSED = "Voice mode stopped because the browser paused the microphone.";
