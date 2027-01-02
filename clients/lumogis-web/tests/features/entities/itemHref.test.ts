// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import { itemHref } from "../../../src/features/entities/itemHref";

describe("itemHref", () => {
  it("opens each kind of item on its own page", () => {
    expect(itemHref({ kind: "document", ref_id: "a b" })).toBe("/documents/a%20b");
    expect(itemHref({ kind: "chat", ref_id: "s1" })).toBe("/chat/s1");
    expect(itemHref({ kind: "note", ref_id: "n1" })).toBe("/capture/n1");
  });
});
