// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — links in a note's own words (LUM-977 step 2b, H1–H4).

import { describe, expect, it } from "vitest";

import { findLinks, linkHost, safeHttpUrl } from "../../../src/features/capture/noteLinks";

describe("findLinks", () => {
  it("H1 finds http and https links and strips a trailing full stop", () => {
    expect(findLinks("see https://a.example/x and http://b.example.")).toEqual(["https://a.example/x", "http://b.example"]);
  });

  it("H2 ignores javascript:, ftp: and bare www., and de-duplicates", () => {
    expect(findLinks("javascript:alert(1) ftp://f.example www.bare.example")).toEqual([]);
    expect(findLinks("https://a.example https://a.example (https://a.example)")).toEqual(["https://a.example"]);
  });

  it("H3 caps at 20 links", () => {
    const text = Array.from({ length: 30 }, (_v, i) => `https://h${i}.example`).join(" ");
    expect(findLinks(text)).toHaveLength(20);
  });
});

describe("safeHttpUrl", () => {
  it("H4 keeps http and https only", () => {
    expect(safeHttpUrl("https://a.example/p")).toBe("https://a.example/p");
    expect(safeHttpUrl("http://a.example")).toBe("http://a.example");
    expect(safeHttpUrl("javascript:alert(1)")).toBeNull();
    expect(safeHttpUrl("data:text/html,x")).toBeNull();
    expect(safeHttpUrl("example.com")).toBeNull();
    expect(safeHttpUrl(null)).toBeNull();
  });

  it("linkHost shows the host without www", () => {
    expect(linkHost("https://www.example.com/a?b=1")).toBe("example.com");
  });
});
