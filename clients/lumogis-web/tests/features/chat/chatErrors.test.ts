// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import {
  CHAT_MODEL_DOWNLOADING_COPY,
  CHAT_MODEL_DOWNLOADING_NOT_KEPT_COPY,
  chatFailureCopy,
} from "../../../src/features/chat/chatErrors";

describe("chatFailureCopy (LUM-1009)", () => {
  it("leaves the copy alone when the chat model is not downloading", () => {
    expect(chatFailureCopy("The model is unavailable right now.", false)).toBe(
      "The model is unavailable right now.",
    );
  });

  it("swaps in the download copy while it is", () => {
    expect(chatFailureCopy("anything", true)).toBe(CHAT_MODEL_DOWNLOADING_COPY);
    expect(CHAT_MODEL_DOWNLOADING_COPY).toBe(
      "Lumogis is still downloading its chat model. Your question is kept — send it again when chat is ready.",
    );
  });

  it("says 'kept' only where the question stays", () => {
    expect(chatFailureCopy("anything", true, false)).toBe(CHAT_MODEL_DOWNLOADING_NOT_KEPT_COPY);
    expect(CHAT_MODEL_DOWNLOADING_NOT_KEPT_COPY).not.toMatch(/kept/);
  });
});
