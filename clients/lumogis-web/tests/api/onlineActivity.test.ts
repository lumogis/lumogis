// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1038 — the client sends the browser's zone, or the one the address names.
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ApiClient } from "../../src/api/client";
import { getHouseholdOnlineActivity, getMyOnlineActivity } from "../../src/api/onlineActivity";

function client() {
  const getJson = vi.fn(async () => ({}));
  return { c: { getJson } as unknown as ApiClient, getJson };
}

afterEach(() => vi.restoreAllMocks());

describe("online activity client", () => {
  it("sends the browser zone when none is given", async () => {
    vi.spyOn(Intl, "DateTimeFormat").mockImplementation(
      () => ({ resolvedOptions: () => ({ timeZone: "Asia/Tokyo" }) }) as unknown as Intl.DateTimeFormat,
    );
    const { c, getJson } = client();
    await getMyOnlineActivity(c, 1);
    expect(getJson).toHaveBeenCalledWith("/api/v1/me/online-activity?week=1&tz=Asia%2FTokyo");
  });

  it("sends the zone it is given in place of the browser's", async () => {
    const { c, getJson } = client();
    await getMyOnlineActivity(c, 1, "UTC");
    expect(getJson).toHaveBeenCalledWith("/api/v1/me/online-activity?week=1&tz=UTC");
    await getHouseholdOnlineActivity(c, 0, "UTC");
    expect(getJson).toHaveBeenLastCalledWith("/api/v1/admin/online-activity?week=0&tz=UTC");
  });

  it("omits tz when the browser cannot name a zone", async () => {
    vi.spyOn(Intl, "DateTimeFormat").mockImplementation(() => {
      throw new Error("no Intl");
    });
    const { c, getJson } = client();
    await getMyOnlineActivity(c, 0);
    expect(getJson).toHaveBeenCalledWith("/api/v1/me/online-activity?week=0");
  });
});
