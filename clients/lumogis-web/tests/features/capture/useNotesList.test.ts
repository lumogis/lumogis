// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Where an acknowledged save lands in the cached notes list (LUM-977 step 3).

import { QueryClient, type InfiniteData } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import type { CaptureListItem, CaptureListResponse } from "../../../src/api/captures";
import {
  NOTES_LIST_KEY,
  NOTES_SEARCH_KEY,
  removeNoteFromCaches,
  writeAckToCaches,
  type NoteAck,
} from "../../../src/features/capture/useNotesList";
import type { DeviceAttachment } from "../../../src/pwa/captureOutbox";
import { listItem } from "./harness";

const OLD = "2026-01-01T00:00:00Z";
const note = (id: string, over: Partial<CaptureListItem> = {}): CaptureListItem =>
  listItem({ id, text: `text ${id}`, updated_at: OLD, ...over });

function setup(...captures: CaptureListItem[]) {
  const qc = new QueryClient();
  const page: CaptureListResponse = { captures, total: captures.length, limit: 30, offset: 0 };
  qc.setQueryData(NOTES_LIST_KEY, { pages: [page], pageParams: [0] });
  qc.setQueryData([...NOTES_SEARCH_KEY, "te"], { pages: [page], pageParams: [0] });
  const invalidate = vi.spyOn(qc, "invalidateQueries");
  const rows = (): CaptureListItem[] =>
    qc.getQueryData<InfiniteData<CaptureListResponse>>(NOTES_LIST_KEY)!.pages[0]!.captures;
  const invalidated = (): string[] => invalidate.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
  return { qc, rows, invalidated, ids: () => rows().map((r) => r.id) };
}

const ack = (serverId: string, over: Partial<NoteAck> = {}): NoteAck => ({
  serverId,
  sent: {},
  attachments: [],
  uploadedNow: 0,
  ...over,
});
const photo: DeviceAttachment = {
  local_attachment_id: "l1",
  kind: "image",
  mime_type: "image/png",
  size_bytes: 1,
  created_at: OLD,
  blob_key: null,
  state: "uploaded",
  server_attachment_id: "a1",
};
const LIST = JSON.stringify(NOTES_LIST_KEY);
const SEARCH = JSON.stringify(NOTES_SEARCH_KEY);

describe("writeAckToCaches", () => {
  it("W21a a tick stays in place with its edit time", () => {
    const s = setup(note("a"), note("b", { text: "- [ ] milk" }));
    writeAckToCaches(s.qc, ack("b", { sent: { text: "- [x] milk" } }));
    expect(s.ids()).toEqual(["a", "b"]);
    expect(s.rows()[1]).toMatchObject({ text: "- [x] milk", updated_at: OLD });
    expect(s.invalidated()).not.toContain(LIST);
    expect(s.invalidated()).toContain(SEARCH);
  });

  it("the chat switch alone does not move a note", () => {
    const s = setup(note("a"), note("b"));
    writeAckToCaches(s.qc, ack("b", { sent: { in_chat: false } }));
    expect(s.ids()).toEqual(["a", "b"]);
    expect(s.rows()[1]).toMatchObject({ in_chat: false, updated_at: OLD });
  });

  it("an earlier upload listed on the row does not make a tick an edit", () => {
    const s = setup(note("a"), note("b", { text: "- [ ] milk", attachment_count: 1 }));
    writeAckToCaches(s.qc, ack("b", { sent: { text: "- [x] milk" }, attachments: [photo] }));
    expect(s.ids()).toEqual(["a", "b"]);
  });

  it("W21b a tick with an upload in the same save moves to the top", () => {
    const s = setup(note("a"), note("b", { text: "- [ ] milk" }));
    writeAckToCaches(s.qc, ack("b", { sent: { text: "- [x] milk" }, attachments: [photo], uploadedNow: 1 }));
    expect(s.ids()).toEqual(["b", "a"]);
    expect(s.rows()[0]!.updated_at).not.toBe(OLD);
  });

  it("W21c a word change goes to the top of Others, after the pinned notes", () => {
    const s = setup(note("p", { pinned: true }), note("a"), note("b"));
    writeAckToCaches(s.qc, ack("b", { sent: { text: "changed" } }));
    expect(s.ids()).toEqual(["p", "b", "a"]);
    expect(s.invalidated()).not.toContain(LIST);
  });

  it("W21d an edit of a pinned note goes to the very top", () => {
    const s = setup(note("p", { pinned: true }), note("q", { pinned: true }), note("a"));
    writeAckToCaches(s.qc, ack("q", { sent: { title: "T" } }));
    expect(s.ids()).toEqual(["q", "p", "a"]);
  });

  it("W21e a pin reads the list and the search again, and shows the pin meanwhile", () => {
    const s = setup(note("a"), note("b"));
    writeAckToCaches(s.qc, ack("b", { sent: { pinned: true } }));
    expect(s.rows()[1]).toMatchObject({ pinned: true, updated_at: OLD });
    expect(s.invalidated()).toEqual(expect.arrayContaining([LIST, SEARCH]));
  });

  it("W21f a page of pinned notes only does not say where an unpinned one goes: read again", () => {
    const s = setup(note("p", { pinned: true }), note("a"));
    writeAckToCaches(s.qc, ack("a", { sent: { text: "changed" } }));
    expect(s.invalidated()).toContain(LIST);
  });

  it("a deleted note leaves the search results too", () => {
    const s = setup(note("a"), note("b"));
    removeNoteFromCaches(s.qc, "a");
    const found = s.qc.getQueryData<InfiniteData<CaptureListResponse>>([...NOTES_SEARCH_KEY, "te"])!;
    expect(found.pages[0]!.captures.map((c) => c.id)).toEqual(["b"]);
    expect(s.invalidated()).toContain(SEARCH);
  });
});
