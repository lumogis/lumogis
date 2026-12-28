// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../../src/api/client";
import { useSaveBrowserTimezone } from "../../../src/features/me/useSaveBrowserTimezone";

const NOTHING_SAVED = { types: [], timezone: null, quiet_hours_start: null, quiet_hours_end: null };

function browserZone(zone: string): void {
  vi.spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions").mockReturnValue({
    timeZone: zone,
  } as Intl.ResolvedDateTimeFormatOptions);
}

function run(prefs: object) {
  const getJson = vi.fn().mockResolvedValue(prefs);
  const patchJson = vi.fn().mockResolvedValue({ ...prefs, timezone: "Australia/Brisbane" });
  const client = { getJson, patchJson } as unknown as ApiClient;
  const queryClient = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  renderHook(() => useSaveBrowserTimezone(client), { wrapper });
  return { getJson, patchJson };
}

afterEach(() => vi.restoreAllMocks());

describe("useSaveBrowserTimezone", () => {
  it("saves the browser's zone, and only the zone, when none is saved", async () => {
    browserZone("Australia/Brisbane");
    const { patchJson } = run(NOTHING_SAVED);
    await waitFor(() => expect(patchJson).toHaveBeenCalledTimes(1));
    expect(patchJson).toHaveBeenCalledWith("/api/v1/me/notification-preferences", {
      timezone: "Australia/Brisbane",
    });
  });

  it.each([
    ["a saved zone", { ...NOTHING_SAVED, timezone: "Europe/Berlin" }, "Australia/Brisbane"],
    [
      "quiet hours set in UTC",
      { ...NOTHING_SAVED, quiet_hours_start: "22:00:00", quiet_hours_end: "07:00:00" },
      "Australia/Brisbane",
    ],
    ["a browser that reports UTC", NOTHING_SAVED, "UTC"],
    ["a browser that reports Etc/UTC", NOTHING_SAVED, "Etc/UTC"],
  ])("leaves %s alone", async (_name, prefs, zone) => {
    browserZone(zone);
    const { getJson, patchJson } = run(prefs);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(getJson.mock.calls.length).toBeLessThanOrEqual(1);
    expect(patchJson).not.toHaveBeenCalled();
  });
});
