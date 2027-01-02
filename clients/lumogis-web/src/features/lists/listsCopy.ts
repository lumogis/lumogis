// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What the Lists page says (LUM-1198). Error lines are keyed on the route's `code`.

export const LISTS_TITLE = "Lists";
export const LOADING_LISTS = "Loading your lists…";
export const NOT_CONNECTED_TITLE = "Shared lists come from Home Assistant.";
export const NOT_CONNECTED_ADMIN = "Connect Home Assistant and everyone at home can share its to-do lists here.";
export const NOT_CONNECTED_MEMBER = "Ask whoever looks after Lumogis to connect Home Assistant.";
export const CONNECT_HOME_ASSISTANT = "Connect Home Assistant";
export const NO_LISTS_TITLE = "No lists yet";
export const NO_LISTS_HELP =
  "Make a list in Home Assistant: open Settings, then Devices and services, add Local to-do and give the list a name. It shows up here.";
export const LOAD_FAILED = "Your lists couldn't be loaded.";
export const OUT_OF_DATE = "These lists may be out of date: Lumogis couldn't refresh them.";
export const UNREADABLE = "Lumogis couldn't read this list.";
export const READ_ONLY = "This list can be read here but not changed.";
export const NOTHING_OPEN = "Nothing on this list.";
export const ADD_LABEL = (list: string) => `Add to ${list}`;
export const ADD_PLACEHOLDER = "Add an item";
export const ADD_BUTTON = "Add";
export const ALREADY_THERE = (text: string) => `“${text}” is already on the list.`;
export const TICKED = (n: number) => `Ticked (${n})`;
export const MORE_ITEMS = (n: number) => `${n} more not shown here.`;
export const MAY_BE_THERE = (text: string) =>
  `Home Assistant didn't answer in time. “${text}” may be on the list: check before you add it again.`;
export const MAY_BE_TICKED = "Home Assistant didn't answer in time. The change may have been made: check the list.";

export const LIST_ERRORS: Readonly<Record<string, string>> = {
  bad_text: "That text can't go on a list. Use up to 200 characters.",
  list_not_found: "That list isn't there any more.",
  list_read_only: "This list can't be changed.",
  list_refused: "Home Assistant didn't accept the change. The list has been reloaded.",
  item_not_found: "That item isn't on the list any more.",
  house_not_connected: "Home Assistant isn't connected.",
  home_assistant_unreachable: "Lumogis couldn't reach Home Assistant.",
  house_busy: "Home Assistant is busy. Try again in a moment.",
  rate_limited: "That was a lot at once. Wait a minute and try again.",
};
export const CHANGE_FAILED = "That didn't work. Try again.";
