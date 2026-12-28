// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1030 W8 — the one parser for a document id in an address, and the state it navigates with.

import { describe, expect, it, vi } from "vitest";

import { navigateToChatWithDocument, parseDocumentId } from "../../../src/features/chat/attachDocument";

describe("parseDocumentId (LUM-1030 W8)", () => {
  it("reads a plain positive id up to Core's range", () => {
    expect(parseDocumentId("5")).toBe(5);
    expect(parseDocumentId("2147483647")).toBe(2147483647);
  });

  it.each([undefined, "", "0", "-1", "5abc", "1e3", " 5", "05", "2147483648", "99999999999"])("%s is not an id", (raw) => {
    expect(parseDocumentId(raw)).toBeNull();
  });
});

describe("navigateToChatWithDocument", () => {
  it("goes to /chat as a new chat with the document id in the state", () => {
    const navigate = vi.fn();
    navigateToChatWithDocument(navigate, 7);
    expect(navigate).toHaveBeenCalledWith("/chat", { state: { newChat: true, attachDocumentId: 7 } });
  });
});
