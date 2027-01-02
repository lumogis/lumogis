// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the cards under a prepared answer say (LUM-1212).

export const NO = "No";
export const FROM = "From";
export const FROM_EARLIER = "From an earlier answer.";
export const REMINDER_DONE = "Reminder set";
export const NOTE_DONE = "Note saved";
export const LIST_DONE = (list: string) => `Added to ${list}`;
export const YOUR_LIST = "your list";

export const WHICH_LIST = "List";
export const PICK_A_LIST = "Pick a list";
export const ADD_ITEMS = (n: number, list: string | null) =>
  n === 0 ? "Tick what to add" : list ? `Add ${n} to ${list}` : `Add ${n} ${n === 1 ? "item" : "items"}`;
export const TRY_AGAIN = "Try again";
export const MAYBE_THERE = "Maybe there already";
export const LEFT_OUT = (items: string[]) =>
  `Left out: ${items.join(", ")} (you have them or they are on the list)`;
export const CHECK_AGAINST = "Check this against";
export const SOMETHING_MISSING = "Something can be missing.";
export const EARLIER_ANSWER = "the earlier answer";
export const YOUR_MESSAGE = "your message";
export const ADDED = "Added";
export const ALREADY_THERE = "Already on the list";
export const MAY_BE_THERE = "May be on the list already, please check";
export const SEE_LISTS = "Lists";

export const NOTE_TITLE = "Title";
export const NOTE_TEXT = "Note";
export const SAVE_NOTE = "Save note";
export const SAVED = "Saved.";
export const OPEN_NOTE = "Open the note";
export const NOTE_CONFLICT = "A version of this note is saved already. Your later changes are not.";
export const LINES_LEFT_OUT = (n: number) =>
  `I left out ${n} ${n === 1 ? "line" : "lines"} with a number that isn't in the source.`;

// An automation for Home Assistant (ADR 454).
export const SAVE_AUTOMATION = "Save automation";
export const AUTOMATION_DONE = "Automation saved";
export const AUTOMATION_SAVED = "Saved. You can change or delete it in Home Assistant.";
export const AUTOMATION_NOT_SAVED = "I couldn't save it just now. Press again.";
export const AUTOMATION_ERRORS: Record<string, string> = {
  house_not_connected: "Home Assistant isn't connected. Nothing was saved.",
  component_missing: "Home Assistant needs the newer Lumogis component. Nothing was saved.",
  changed: "Something changed in your home since this card was made. Ask again. Nothing was saved.",
  off_limits: "Locks, alarms and garage, gate and door openers are off limits, also in automations. Nothing was saved.",
  refused: "Home Assistant didn't accept this automation. Nothing was saved.",
  not_fetched: "Home Assistant couldn't reach Lumogis. Press again.",
  not_editable: "Lumogis can't add to your automations file, or Home Assistant doesn't load it. Nothing was saved.",
  rate_limited: "Too many tries. Wait a minute and press again.",
  home_assistant_unreachable: "I couldn't reach Home Assistant just now. Nothing was saved.",
  house_busy: "Your home is busy just now. Try again in a moment.",
  save_unknown: "I'm not sure it was saved. Press again: it is never saved twice.",
};
export const AUTOMATION_BAD_REQUEST = "This card can't be saved. Ask again. Nothing was saved.";
