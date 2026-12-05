// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { afterEach, describe, expect, it, vi } from "vitest";

import { getChatSavedNoteSeen, markChatSavedNoteSeen } from "../../src/design/chatSavedNote";

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("chatSavedNote", () => {
  it("is not seen by default and seen after mark", () => {
    expect(getChatSavedNoteSeen()).toBe(false);
    markChatSavedNoteSeen();
    expect(getChatSavedNoteSeen()).toBe(true);
  });

  it("blocked storage reads as not seen and mark does not throw", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(getChatSavedNoteSeen()).toBe(false);
    expect(() => markChatSavedNoteSeen()).not.toThrow();
  });
});
