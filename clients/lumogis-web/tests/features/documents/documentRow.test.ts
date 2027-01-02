// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import type { DocumentSummary } from "../../../src/api/documents";
import { docIsShared, readingStatus, rowFacts, whoSeesIt } from "../../../src/features/documents/documentRow";
import { formatDateTime } from "../../../src/util/formatTimestamp";

function doc(over: Record<string, unknown> = {}): DocumentSummary {
  return {
    document_id: 1,
    in_flight_job_id: null,
    display_name: "a.pdf",
    file_path: "/uploads/u/a.pdf",
    file_type: ".pdf",
    chunk_count: 1,
    entity_count: 0,
    scope: "personal",
    status: "indexed",
    indexed_at: "2026-06-01T12:00:00Z",
    error_message: null,
    ...over,
  } as unknown as DocumentSummary;
}

describe("whoSeesIt", () => {
  it("says Built in for a system document, even with a share_status", () => {
    expect(whoSeesIt(doc({ scope: "system" }))).toBe("Built in");
    expect(whoSeesIt(doc({ scope: "system", share_status: "shared" }))).toBe("Built in");
  });

  it("says Only you for personal, with or without share_status", () => {
    expect(whoSeesIt(doc({ share_status: "personal" }))).toBe("Only you");
    expect(whoSeesIt(doc())).toBe("Only you");
  });

  it("says Family for an owner's shared and a member's shared row", () => {
    expect(whoSeesIt(doc({ share_status: "shared", is_owner: true }))).toBe("Family");
    expect(whoSeesIt(doc({ scope: "shared" }))).toBe("Family");
  });

  it("keeps the in-flight share words", () => {
    expect(whoSeesIt(doc({ share_status: "sharing" }))).toBe("Sharing…");
    expect(whoSeesIt(doc({ share_status: "unsharing" }))).toBe("Unsharing…");
    expect(whoSeesIt(doc({ share_status: "partial" }))).toBe("Shared (finishing)");
  });
});

describe("readingStatus", () => {
  it("is null for a finished document", () => {
    expect(readingStatus(doc({ status: "indexed" }))).toBeNull();
  });
  it("says Reading… for indexing and for an unknown state", () => {
    expect(readingStatus(doc({ status: "indexing" }))).toEqual({ text: "Reading…", tone: "muted" });
    expect(readingStatus(doc({ status: "queued" }))).toEqual({ text: "Reading…", tone: "muted" });
  });
  it("says it could not read a failed one, as a danger", () => {
    expect(readingStatus(doc({ status: "failed" }))).toEqual({ text: "Couldn't read this file", tone: "danger" });
  });
});

describe("rowFacts", () => {
  it("has no date when indexed_at is null", () => {
    expect(rowFacts(doc({ indexed_at: null })).date).toBeNull();
  });
  it("labels the day, with no time of day", () => {
    const iso = "2026-12-12T09:30:00Z";
    expect(rowFacts(doc({ indexed_at: iso })).date).toBe(`Read on ${formatDateTime(iso, { withTime: false })}`);
    expect(rowFacts(doc({ indexed_at: iso })).date).not.toMatch(/\d:\d\d/);
  });
  it("passes an unparseable date through as it came", () => {
    expect(rowFacts(doc({ indexed_at: "not-a-date" })).date).toBe("Read on not-a-date");
  });
});

describe("docIsShared", () => {
  it("is true for partial and for scope shared, false for sharing", () => {
    expect(docIsShared(doc({ share_status: "partial" }))).toBe(true);
    expect(docIsShared(doc({ scope: "shared" }))).toBe(true);
    expect(docIsShared(doc({ share_status: "sharing" }))).toBe(false);
  });
});

describe("whoSeesIt for the family folder (LUM-893)", () => {
  it("says In the family folder for a document the folder shares", () => {
    expect(whoSeesIt(doc({ share_status: "shared", in_family_folder: true }))).toBe(
      "In the family folder",
    );
    expect(whoSeesIt(doc({ scope: "shared", in_family_folder: true }))).toBe("In the family folder");
  });
});
