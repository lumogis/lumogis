// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import { GENERAL_STARTERS } from "../../src/copy/starters";

describe("GENERAL_STARTERS (LUM-1009)", () => {
  it("has exactly three, each a short sentence", () => {
    expect(GENERAL_STARTERS).toHaveLength(3);
    for (const q of GENERAL_STARTERS) {
      expect(q.endsWith(".")).toBe(true);
      expect(q.split(/\s+/).length).toBeLessThanOrEqual(12);
    }
  });

  it("needs no documents", () => {
    for (const q of GENERAL_STARTERS) {
      expect(q).not.toMatch(/document|file|library|upload/i);
    }
  });
});
