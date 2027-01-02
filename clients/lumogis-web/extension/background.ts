// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Opens the panel from the toolbar button, and, while "Start searches from chat" is on, asks home
// for a search every time the alarm rings. Chrome wakes this worker for an event only when its
// listener is added here, at the top, without waiting for anything.

import { browserDeps, closeLeftWindow, endWindow } from "./src/browserDeps";
import { getConnection } from "./src/connection";
import { askHome } from "./src/fromChat";
import { homeFor } from "./src/home";
import { allowedSites } from "./src/siteAccess";
import { ALARM, isSwitchedOn, keepAlarm } from "./src/switch";

async function ring(): Promise<void> {
  const connection = await getConnection();
  if (!connection) return;
  await askHome({
    switchedOn: isSwitchedOn,
    searching: async () => ((await navigator.locks.query()).held ?? []).some((lock) => lock.name === "lumogis-search"),
    sites: async () => ({
      allowed: await allowedSites(new URL(connection.origin).hostname),
      told: ((await chrome.storage.local.get("told")).told as string[] | undefined) ?? [],
    }),
    language: navigator.language,
    home: homeFor(connection),
    runDeps: (host) => browserDeps(connection, host),
    endWindow,
    closeLeftWindow,
    onSwitchedOff(stop) {
      const changed = (changes: Record<string, chrome.storage.StorageChange>, area: string): void => {
        if (area !== "local") return;
        const off = changes.fromChat && changes.fromChat.newValue !== true;
        if (off || (changes.connection && !changes.connection.newValue)) stop();
      };
      chrome.storage.onChanged.addListener(changed);
      return () => chrome.storage.onChanged.removeListener(changed);
    },
    keepAwake: () => void chrome.runtime.getPlatformInfo(),
  });
}

void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
void chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) void ring();
});
chrome.runtime.onStartup.addListener(() => void keepAlarm());
chrome.runtime.onInstalled.addListener(() => void keepAlarm());
