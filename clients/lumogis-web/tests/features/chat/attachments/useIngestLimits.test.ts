// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1048 — acceptFromLimits: `only: "images"` for the Add sheet's Camera and Photos;
// the old call shape (Files, the Library) is unchanged.

import { describe, expect, it } from "vitest";

import type { IngestLimits } from "../../../../src/api/chatAttachments";
import { acceptFromLimits } from "../../../../src/features/chat/attachments/useIngestLimits";

const LIMITS = {
  document_extensions: [".pdf", ".md"],
  image_extensions: [".jpg", ".webp"],
  image_mime_types: ["image/jpeg", "image/webp"],
} as IngestLimits;

describe("acceptFromLimits", () => {
  it("documents only without photos; documents and photos with them (unchanged)", () => {
    expect(acceptFromLimits(LIMITS, { photos: false })).toBe(".pdf,.md");
    expect(acceptFromLimits(LIMITS, { photos: true })).toBe(".pdf,.md,.jpg,.webp,image/jpeg,image/webp");
  });
  it("only: images gives the photo types and no document", () => {
    expect(acceptFromLimits(LIMITS, { photos: true, only: "images" })).toBe(".jpg,.webp,image/jpeg,image/webp");
    expect(acceptFromLimits(LIMITS, { photos: false, only: "images" })).toBe(".jpg,.webp,image/jpeg,image/webp");
  });
  it("undefined while the limits are unknown", () => {
    expect(acceptFromLimits(null, { photos: true, only: "images" })).toBeUndefined();
  });
});
