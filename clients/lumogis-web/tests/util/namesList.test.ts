// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import { namesList } from "../../src/util/namesList";

describe("namesList", () => {
  it.each([
    [[], ""],
    [["Ben"], "Ben"],
    [["Ben", "Cleo"], "Ben and Cleo"],
    [["You", "Ben", "Cleo"], "You, Ben and Cleo"],
  ])("joins %j", (names, joined) => {
    expect(namesList(names)).toBe(joined);
  });
});
