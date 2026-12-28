// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest — what a grid card shows (LUM-977 step 2b, H10–H12).

import { describe, expect, it } from "vitest";

import type { CaptureListItem } from "../../../src/api/captures";
import {
  buildGridNotes,
  fromDevice,
  fromServer,
  noteMarks,
  pickRowPerServerId,
  type NoteSummary,
} from "../../../src/features/capture/noteSummary";
import type { DeviceNote } from "../../../src/pwa/captureOutbox";

const item = (over: Partial<CaptureListItem> = {}): CaptureListItem => ({
  id: "srv-1",
  capture_type: "text",
  title: "Server title",
  text: "server text",
  url: null,
  status: "indexed",
  in_chat: true,
  recall_state: "current",
  pinned: false,
  learned: false,
  attachment_count: 0,
  transcript_count: 0,
  link_not_read: false,
  created_at: "2026-12-08T10:00:00Z",
  updated_at: "2026-12-08T10:00:00Z",
  ...over,
});

const row = (over: Partial<DeviceNote> = {}): DeviceNote => ({
  v: 2,
  local_capture_id: "edit-srv-1",
  origin: "edit",
  owner_user_id: "u1",
  fields: { title: "Server title", text: "my edit", url: null, in_chat: true, pinned: false },
  base: { title: "Server title", text: "server text", url: null, in_chat: true, pinned: false },
  attachments: [],
  rev: 2,
  acked_rev: 1,
  created_at: "2026-12-08T10:01:00Z",
  updated_at: "2026-12-08T10:02:00Z",
  status: "idle",
  last_error: null,
  server_capture_id: "srv-1",
  ...over,
});

const summary = (over: Partial<NoteSummary> = {}): NoteSummary => ({
  key: "k",
  href: "/capture/x",
  title: "",
  text: "",
  url: null,
  tags: [],
  attachmentCount: 0,
  device: false,
  pending: false,
  inChat: true,
  pinned: false,
  recallState: "current",
  learned: false,
  linkPageTitle: null,
  linkNotRead: false,
  updatedAt: "2026-12-08T10:00:00Z",
  ...over,
});

describe("link pages (LUM-1102)", () => {
  it("the card shows the server's first read page title and the quiet mark, never from a device-only note", () => {
    const s = fromServer(item({ link_page_title: "Heat pumps explained", link_not_read: false }));
    expect(s).toMatchObject({ linkPageTitle: "Heat pumps explained", linkNotRead: false });
    expect(fromServer(item({ link_not_read: true })).linkNotRead).toBe(true);
    expect(fromServer(item()).linkPageTitle).toBeNull();
    expect(fromDevice(row())).toMatchObject({ linkPageTitle: null, linkNotRead: false });
  });
});

describe("Learned", () => {
  it("comes from the server row, never from a device-only note, and marks the card", () => {
    expect(fromServer(item({ learned: true })).learned).toBe(true);
    expect(fromServer(item({ learned: true }), row()).learned).toBe(true); // stays after an edit
    expect(fromDevice(row()).learned).toBe(false);
    expect(noteMarks(summary({ learned: true }))).toEqual(["learned"]);
  });
});

describe("noteMarks", () => {
  it("H10 a pending row is not synced; out of chat is Not in chat; catching up is Not in chat yet", () => {
    expect(noteMarks(summary({ pending: true }))).toEqual(["not_synced"]);
    expect(noteMarks(summary({ inChat: false, recallState: "catching_up" }))).toEqual(["not_in_chat"]);
    expect(noteMarks(summary({ inChat: true, recallState: "catching_up" }))).toEqual(["catching_up"]);
    expect(noteMarks(summary())).toEqual([]);
  });
});

describe("fromServer", () => {
  it("H11 a row that changed only its text shows the row's text and the server's current title", () => {
    const s = fromServer(item({ title: "Renamed elsewhere" }), row());
    expect(s.text).toBe("my edit");
    expect(s.title).toBe("Renamed elsewhere");
    expect(s.pending).toBe(true);
    expect(s.key).toBe("srv:srv-1");
  });

  it("H11 a card with no row is the server card unchanged", () => {
    const s = fromServer(item());
    expect(s).toMatchObject({ title: "Server title", text: "server text", pending: false, device: false });
  });
});

describe("pending and rows", () => {
  it("H12 a live lease is not 'not synced'; an expired lease is", () => {
    const now = 1_000_000;
    const leased = row({ status: "syncing", sync_lease: { tab_id: "t", until: now + 5_000 } });
    expect(fromDevice(leased, now).pending).toBe(false);
    const expired = row({ status: "syncing", sync_lease: { tab_id: "t", until: now - 1 } });
    expect(fromDevice(expired, now).pending).toBe(true);
  });

  it("H12 of a pending and a clean row for one server id, the pending one wins", () => {
    const clean = row({ local_capture_id: "a", rev: 3, acked_rev: 3, updated_at: "2026-12-08T11:00:00Z" });
    const pending = row({ local_capture_id: "b", updated_at: "2026-12-08T09:00:00Z" });
    expect(pickRowPerServerId([clean, pending]).get("srv-1")!.local_capture_id).toBe("b");
    const newer = row({ local_capture_id: "c", updated_at: "2026-12-08T12:00:00Z" });
    expect(pickRowPerServerId([pending, newer]).get("srv-1")!.local_capture_id).toBe("c");
  });

  it("a device-only row links to its device route; one with a server id to the note", () => {
    expect(fromDevice(row({ server_capture_id: undefined, local_capture_id: "n1" })).href).toBe("/capture/device/n1");
    expect(fromDevice(row()).href).toBe("/capture/srv-1");
  });
});

describe("pinned and others", () => {
  it("W20 splits the grid, device-only notes first in their section, an unsent pin wins", () => {
    const deviceOnly = row({ local_capture_id: "d1", server_capture_id: undefined, origin: "new", base: null });
    const pinnedDevice = row({
      local_capture_id: "d2",
      server_capture_id: undefined,
      origin: "new",
      base: null,
      fields: { title: "", text: "p", url: null, in_chat: true, pinned: true },
    });
    const unsentPin = row({
      fields: { title: "Server title", text: "server text", url: null, in_chat: true, pinned: true },
    });
    const grid = buildGridNotes(
      [deviceOnly, pinnedDevice, unsentPin],
      [item({ id: "srv-2", pinned: true }), item(), item({ id: "srv-3" })],
    );
    expect(grid.pinned.map((n) => n.key)).toEqual(["dev:d2", "srv:srv-2", "srv:srv-1"]);
    expect(grid.others.map((n) => n.key)).toEqual(["dev:d1", "srv:srv-3"]);
  });
});
