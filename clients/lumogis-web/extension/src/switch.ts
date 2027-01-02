// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// "Start searches from chat": off until the member switches it on in the panel. Only then does the
// alarm ring and the background worker ask home for a search.

export const ALARM = "fromChat";
// Chrome's shortest alarm; an older Chrome takes a minute. An unpacked test build may ring faster.
const EVERY_MINUTES = import.meta.env.MODE === "e2e" ? 0.05 : 0.5;

export async function isSwitchedOn(): Promise<boolean> {
  return (await chrome.storage.local.get("fromChat")).fromChat === true;
}

/** Sets the alarm again when Chrome has dropped it, as it may at a restart or an update. */
export async function keepAlarm(): Promise<void> {
  if ((await isSwitchedOn()) && !(await chrome.alarms.get(ALARM))) await chrome.alarms.create(ALARM, { periodInMinutes: EVERY_MINUTES });
}

export async function setSwitch(on: boolean): Promise<void> {
  if (on) {
    await chrome.storage.local.set({ fromChat: true });
    await keepAlarm();
  } else {
    await chrome.storage.local.remove("fromChat");
    await chrome.alarms.clear(ALARM);
  }
}
