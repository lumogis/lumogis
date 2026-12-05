// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Dates use the local-time constructor, so the tests do not depend on the runner's time zone.
import { describe, expect, it } from "vitest";

import { formatMessageTime } from "../../../src/features/chat/messageTime";
import { formatDateTime } from "../../../src/util/formatTimestamp";

const NOW = new Date(2026, 10, 24, 20, 0).getTime(); // Tuesday 24 Nov 2026, 20:00
const at = (y: number, mo: number, d: number, h: number, mi: number): number => new Date(y, mo - 1, d, h, mi).getTime();

describe("formatMessageTime", () => {
  it("formats today as HH:MM 24-hour", () => {
    expect(formatMessageTime(at(2026, 11, 24, 18, 3), NOW).label).toBe("18:03");
  });

  it("formats within the last six days with the weekday", () => {
    expect(formatMessageTime(at(2026, 11, 18, 18, 3), NOW).label).toBe("Wed 18:03");
  });

  it("counts calendar days at the six-day boundary", () => {
    expect(formatMessageTime(at(2026, 11, 18, 0, 1), NOW).label).toBe("Wed 00:01");
    expect(formatMessageTime(at(2026, 11, 17, 23, 59), NOW).label).toBe("17 Nov, 23:59");
  });

  it("formats older same-year dates as day month, time", () => {
    expect(formatMessageTime(at(2026, 11, 10, 18, 3), NOW).label).toBe("10 Nov, 18:03");
  });

  it("adds the year for another year", () => {
    expect(formatMessageTime(at(2025, 11, 24, 18, 3), NOW).label).toBe("24 Nov 2025, 18:03");
  });

  it("never prints AM/PM", () => {
    expect(formatMessageTime(at(2026, 11, 24, 6, 3), NOW).label).toBe("06:03");
    expect(formatMessageTime(at(2026, 11, 24, 18, 3), NOW).label).toBe("18:03");
  });

  it("matches formatDateTime for another year", () => {
    const ts = at(2025, 11, 24, 18, 3);
    expect(formatMessageTime(ts, NOW).label).toBe(formatDateTime(new Date(ts).toISOString()));
  });

  it("full is a complete date and time", () => {
    const { full } = formatMessageTime(at(2026, 11, 24, 18, 3), NOW);
    expect(full).toContain("2026");
    expect(full).toContain("18:03");
  });

  it("midnight boundary: 23:59 yesterday is the weekday form, not 23:59", () => {
    const now = new Date(2026, 10, 24, 0, 1).getTime();
    expect(formatMessageTime(at(2026, 11, 23, 23, 59), now).label).toBe("Mon 23:59");
  });
});
