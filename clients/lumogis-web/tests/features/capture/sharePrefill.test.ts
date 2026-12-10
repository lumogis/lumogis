// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — what a share opens a new note with (LUM-977 step 2b, H5–H9).

import { describe, expect, it } from "vitest";

import {
  clampCaptureField,
  MAX_CAPTURE_TEXT,
  MAX_CAPTURE_TITLE,
  sanitizeShareTargetUrl,
  shareSeed,
} from "../../../src/features/capture/sharePrefill";

const q = (s: string): URLSearchParams => new URLSearchParams(s);

describe("shareSeed", () => {
  it("H5 title, text and url give the text and the link on its own line", () => {
    expect(shareSeed(q("title=T&text=hello&url=https://x.example/a"))).toEqual({
      title: "T",
      text: "hello\nhttps://x.example/a",
    });
  });

  it("H6 a text that already holds the url is left alone", () => {
    expect(shareSeed(q("text=see%20https://x.example/a%20now&url=https://x.example/a"))).toEqual({
      title: "",
      text: "see https://x.example/a now",
    });
  });

  it("H7 a javascript: url is dropped", () => {
    expect(shareSeed(q("title=T&text=hi&url=javascript:alert(1)"))).toEqual({ title: "T", text: "hi" });
    expect(shareSeed(q("url=javascript:alert(1)"))).toBeNull();
    expect(sanitizeShareTargetUrl("ftp://x.example")).toBe("");
    expect(sanitizeShareTargetUrl("  https://x.example ")).toBe("https://x.example");
  });

  it("H8 clamps the title and the text; a maximum-length text plus a url keeps the whole url as the last line", () => {
    const long = shareSeed(new URLSearchParams({ title: "t".repeat(400), text: "x".repeat(40_000) }))!;
    expect(long.title).toHaveLength(MAX_CAPTURE_TITLE);
    expect(long.text).toHaveLength(MAX_CAPTURE_TEXT);

    const url = "https://x.example/" + "p".repeat(50);
    const withUrl = shareSeed(new URLSearchParams({ text: "x".repeat(32_000), url }))!;
    expect(withUrl.text.length).toBeLessThanOrEqual(MAX_CAPTURE_TEXT);
    expect(withUrl.text.endsWith(`\n${url}`)).toBe(true);
    expect(clampCaptureField("abc", 2)).toBe("ab");
  });

  it("H9 no params gives null", () => {
    expect(shareSeed(q(""))).toBeNull();
    expect(shareSeed(q("other=1"))).toBeNull();
  });

  it("a shared url alone becomes the text", () => {
    expect(shareSeed(q("url=https://x.example/a"))).toEqual({ title: "", text: "https://x.example/a" });
  });
});
