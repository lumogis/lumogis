// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Lumogis needs a member's zone for whole-day calendar events, so the signed-in shell
// saves this browser's zone when the member has none. A saved zone is never replaced.

import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";

import type { ApiClient } from "../../api/client";
import { fetchNotificationPreferences, patchNotificationPreference } from "../../api/notificationPreferences";

// What a browser that hides its zone (or a machine nobody set up) reports.
export const UTC_NAMES = /^(Etc\/)?(UTC|UCT|GMT|Universal|Zulu|Greenwich)$/;

export function useSaveBrowserTimezone(client: ApiClient): void {
  const queryClient = useQueryClient();

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      if (!zone || UTC_NAMES.test(zone)) return;
      const prefs = await fetchNotificationPreferences(client);
      // Quiet hours set without a zone run in the server's zone, else UTC; saving one would move them.
      if (cancelled || prefs.timezone || prefs.quiet_hours_start || prefs.quiet_hours_end) return;
      const saved = await patchNotificationPreference(client, { timezone: zone });
      if (!cancelled) queryClient.setQueryData(["me", "notification-preferences"], saved);
    })().catch(() => {
      // Tried again the next time Lumogis is opened.
    });
    return () => {
      cancelled = true;
    };
  }, [client, queryClient]);
}
