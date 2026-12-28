// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// What counts as a search, and what this device can match (LUM-977 step 3).

import { describe, expect, it } from "vitest";

import {
  matchesDeviceNote,
  noteSearchView,
  searchTerm,
  type NoteSearchQueryState,
} from "../../../src/features/capture/useNotesSearch";
import { listItem } from "./harness";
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

describe("noteSearchView (what a notes search shows, both pages)", () => {
  const page = (ids: string[]) => ({
    pages: [{ captures: ids.map((id) => listItem({ id, text: `server ${id}` })), total: ids.length, limit: 30, offset: 0 }],
    pageParams: [0],
  });
  const answered = (ids: string[]): NoteSearchQueryState => ({
    data: page(ids),
    fetchStatus: "idle",
    isError: false,
    isSuccess: true,
    isPlaceholderData: false,
  });
  const milk = { ...row({ text: "milk on this device" }), local_capture_id: "d-milk" };
  const bread = { ...row({ text: "bread" }), local_capture_id: "d-bread" };

  it("NV1 online, answered: the server's matches, settled", () => {
    const v = noteSearchView({ q: "milk", online: true, search: answered(["n1"]), devicePending: [] });
    expect(v.found.map((c) => c.id)).toEqual(["n1"]);
    expect(v).toMatchObject({ offline: false, failed: false, settled: true });
  });

  it("NV2 offline: no server rows, only this device's matching notes", () => {
    const v = noteSearchView({ q: "milk", online: false, search: answered(["n1"]), devicePending: [milk, bread] });
    expect(v.found).toEqual([]);
    expect(v.deviceMatches.map((r) => r.local_capture_id)).toEqual(["d-milk"]);
    expect(v).toMatchObject({ offline: true, failed: false, settled: true });
  });

  it("NV3 a failed search keeps this device's matches and says it failed", () => {
    const v = noteSearchView({
      q: "milk",
      online: true,
      search: { fetchStatus: "idle", isError: true, isSuccess: false, isPlaceholderData: false },
      devicePending: [milk],
    });
    expect(v).toMatchObject({ found: [], failed: true, offline: false });
    expect(v.deviceMatches).toHaveLength(1);
  });

  it("NV4 an unsent edit of a found note is a match even if its words don't match", () => {
    const edit = { ...row({ text: "words changed" }), local_capture_id: "e1", origin: "edit" as const, server_capture_id: "n1" };
    const v = noteSearchView({ q: "milk", online: true, search: answered(["n1"]), devicePending: [edit] });
    expect(v.deviceMatches.map((r) => r.local_capture_id)).toEqual(["e1"]);
  });

  it("NV5 a paused query counts as offline", () => {
    const v = noteSearchView({
      q: "milk",
      online: true,
      search: { ...answered(["n1"]), fetchStatus: "paused" },
      devicePending: [],
    });
    expect(v).toMatchObject({ offline: true, found: [], settled: true });
  });

  it("an answer kept from the previous words is not settled", () => {
    const v = noteSearchView({
      q: "milk",
      online: true,
      search: { ...answered(["n1"]), isPlaceholderData: true, fetchStatus: "fetching" },
      devicePending: [],
    });
    expect(v.settled).toBe(false);
  });
});
