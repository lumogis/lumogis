// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What counts as a search, and what this device can match (LUM-977 step 3).

import { describe, expect, it } from "vitest";

import { matchesDeviceNote, searchTerm } from "../../../src/features/capture/useNotesSearch";
import { shareSeed } from "../../../src/features/capture/sharePrefill";
import { EMPTY_FIELDS, type DeviceNote } from "../../../src/pwa/captureOutbox";

const row = (fields: Partial<DeviceNote["fields"]>): DeviceNote => ({
  v: 2,
  local_capture_id: "n1",
  origin: "new",
  owner_user_id: "u1",
  fields: { ...EMPTY_FIELDS, ...fields },
  base: null,
  attachments: [
    { local_attachment_id: "a", kind: "audio", mime_type: "audio/webm", size_bytes: 1, created_at: "x", blob_key: "zebra", state: "pending" },
  ],
  rev: 1,
  acked_rev: 0,
  created_at: "x",
  updated_at: "x",
  status: "idle",
  last_error: null,
});

describe("notes search", () => {
  it("needs two characters, counted as the server counts them", () => {
    expect(searchTerm(null)).toBe("");
    expect(searchTerm("   ")).toBe("");
    expect(searchTerm(" a ")).toBe("");
    expect(searchTerm("🥛")).toBe(""); // one character to the server, two code units here
    expect(searchTerm(" mi ")).toBe("mi");
    expect(searchTerm("m".repeat(300))).toHaveLength(200);
  });

  it("W23 matches title, text and url in any case, not attachments", () => {
    expect(matchesDeviceNote(row({ title: "Oat MILK" }), "milk")).toBe(true);
    expect(matchesDeviceNote(row({ text: "buy milk" }), "MIL")).toBe(true);
    expect(matchesDeviceNote(row({ url: "https://example.org/milk" }), "milk")).toBe(true);
    expect(matchesDeviceNote(row({ text: "bread" }), "zebra")).toBe(false);
  });

  it("W26 a search in the URL is not a share", () => {
    expect(shareSeed(new URLSearchParams("q=milk"))).toBeNull();
    expect(shareSeed(new URLSearchParams("q=milk&text=hello"))).toEqual({ title: "", text: "hello" });
  });
});
