// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it } from "vitest";

import { formatPageRange, formatPages, sourceItems, sourceNames } from "../../../src/features/chat/sourceNames";

describe("sourceNames", () => {
  it("drops Core's file id prefix and the folders", () => {
    expect(
      sourceNames([{ file_path: "/workspace/uploads/u1/793df19f88a64bba9137da1f189206c5_boiler-invoice.pdf" }]),
    ).toEqual(["boiler-invoice.pdf"]);
  });

  it("lists each file once, in ranked order", () => {
    expect(
      sourceNames([
        { file_path: "/w/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_car-policy-2026.pdf" },
        { file_path: "/w/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb_home-insurance-2026.pdf" },
        { file_path: "/w/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_car-policy-2026.pdf" },
      ]),
    ).toEqual(["car-policy-2026.pdf", "home-insurance-2026.pdf"]);
  });

  it("keeps names without an id, such as watched-folder files", () => {
    expect(sourceNames([{ file_path: "/data/documents/manuals/oven.pdf" }])).toEqual(["oven.pdf"]);
  });
});

describe("sourceItems", () => {
  it("reads document_id and snippet from a saved ref", () => {
    expect(
      sourceItems([{ file_path: "/w/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_car.pdf", document_id: 7, snippet: "Cover ends in May" }]),
    ).toEqual([{ name: "car.pdf", documentId: 7, snippet: "Cover ends in May", pages: [] }]);
  });

  it("marks a ref with no document_id key as legacy, and a null id as gone (not legacy)", () => {
    const [legacy] = sourceItems([{ file_path: "/w/old.pdf" }]);
    expect(legacy).toMatchObject({ name: "old.pdf", documentId: null, legacy: true });
    const [gone] = sourceItems([{ file_path: "/w/gone.pdf", document_id: null, snippet: "leaked" }]);
    expect(gone).toEqual({ name: "gone.pdf", documentId: null, snippet: null, pages: [] });
    expect(gone.legacy).toBeUndefined();
  });

  it("dedupes by document id, else by name, keeping distinct documents with the same name", () => {
    const items = sourceItems([
      { file_path: "/w/a.pdf", document_id: 1 },
      { file_path: "/x/a.pdf", document_id: 1 },
      { file_path: "/y/a.pdf", document_id: 2 },
      { file_path: "/z/b.pdf", document_id: null },
      { file_path: "/z/b.pdf", document_id: null },
    ]);
    expect(items.map((i) => [i.name, i.documentId])).toEqual([
      ["a.pdf", 1],
      ["a.pdf", 2],
      ["b.pdf", null],
    ]);
  });
});

describe("pages (LUM-972)", () => {
  it("formatPages", () => {
    expect(formatPages([])).toBeNull();
    expect(formatPages([3])).toBe("p. 3");
    expect(formatPages([3, 5])).toBe("pp. 3, 5");
    expect(formatPages([1, 2, 3, 4])).toBe("pp. 1, 2, 3, …");
  });

  it("formatPageRange", () => {
    expect(formatPageRange(3, 4)).toBe("pp. 3\u20134");
    expect(formatPageRange(3, 3)).toBe("p. 3");
    expect(formatPageRange(3, null)).toBe("p. 3");
    expect(formatPageRange(null, null)).toBeNull();
    expect(formatPageRange(undefined, 4)).toBeNull();
    expect(formatPageRange(5, 3)).toBe("p. 5");
  });

  it("folds two citations of one document on pages 5 and 3 into one item with sorted pages", () => {
    const items = sourceItems([
      { file_path: "/w/a.pdf", document_id: 1, page_start: 5 },
      { file_path: "/w/a.pdf", document_id: 1, page_start: 3 },
    ]);
    expect(items).toHaveLength(1);
    expect(items[0].pages).toEqual([3, 5]);
  });

  it("legacy refs without page keys have no pages; junk values are ignored", () => {
    expect(sourceItems([{ file_path: "/w/old.pdf" }])[0].pages).toEqual([]);
    expect(sourceItems([{ file_path: "/w/x.pdf", page_start: 0 }])[0].pages).toEqual([]);
    expect(sourceItems([{ file_path: "/w/x.pdf", page_start: null }])[0].pages).toEqual([]);
  });
});
