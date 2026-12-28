// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it } from "vitest";

import { PHANTOM_TRANSCRIPTS, shouldSend } from "@/features/voice/transcriptGuard";

const SPOKEN = ["The freezer list has peas and bread."];

describe("shouldSend", () => {
  it("drops a phantom phrase and keeps the same words inside a real question", () => {
    expect(shouldSend({ text: "Thank you.", voicedMs: 900, nearPlayback: false, recentSpoken: [] })).toBe("noise");
    expect(
      shouldSend({ text: "Thank you for the freezer list", voicedMs: 900, nearPlayback: false, recentSpoken: [] }),
    ).toBe("send");
  });

  it("drops an utterance with too little voiced time, whatever it says", () => {
    expect(shouldSend({ text: "What is in the freezer", voicedMs: 200, nearPlayback: false, recentSpoken: [] })).toBe(
      "noise",
    );
  });

  it("drops an empty transcript", () => {
    expect(shouldSend({ text: "  ", voicedMs: 900, nearPlayback: false, recentSpoken: [] })).toBe("noise");
    expect(PHANTOM_TRANSCRIPTS).toContain("");
  });

  it("calls a barge-in that repeats Lumogis an echo; the same text elsewhere is a question", () => {
    const text = "the freezer list has peas";
    expect(shouldSend({ text, voicedMs: 900, nearPlayback: true, recentSpoken: SPOKEN })).toBe("echo");
    expect(shouldSend({ text, voicedMs: 900, nearPlayback: false, recentSpoken: SPOKEN })).toBe("send");
  });

  it("keeps a real interruption that shares few words with the answer", () => {
    expect(shouldSend({ text: "Stop, what about the fridge", voicedMs: 900, nearPlayback: true, recentSpoken: SPOKEN })).toBe(
      "send",
    );
  });
});
