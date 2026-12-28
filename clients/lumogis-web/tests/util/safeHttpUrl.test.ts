// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import { safeHttpUrl } from "../../src/util/safeHttpUrl";

describe("safeHttpUrl", () => {
  it("keeps http and https URLs as they are", () => {
    expect(safeHttpUrl("https://a.example/p")).toBe("https://a.example/p");
    expect(safeHttpUrl("http://a.example")).toBe("http://a.example");
  });

  it.each([
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    " javascript:alert(1)",
    "java\nscript:alert(1)",
    "data:text/html,x",
    "example.com",
    "/relative",
    "",
    null,
    undefined,
  ])("refuses %j", (value) => {
    expect(safeHttpUrl(value)).toBeNull();
  });
});
