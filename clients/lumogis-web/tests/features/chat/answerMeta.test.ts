// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the pure helpers behind "how Lumogis answered" (LUM-1013): the model label,
// the step text and the long-chat rule. W2, W3, W4.

import { describe, expect, it } from "vitest";

import type { ModelDescriptor } from "../../../src/api/models";
import { answerRanWrite, longChatState, modelLabel, stepText, worseState } from "../../../src/features/chat/answerMeta";

const catalog: ModelDescriptor[] = [
  { id: "llama", label: "Llama 3.2", is_local: true, enabled: true, provider: "ollama", accepts_images: false },
  { id: "claude", label: "Claude", is_local: false, enabled: true, provider: "anthropic", accepts_images: true },
];

describe("modelLabel (W2)", () => {
  it("names a local model 'Local · <label>'", () => {
    expect(modelLabel("llama", catalog)).toBe("Local · Llama 3.2");
  });
  it("names an online model '<label> · online'", () => {
    expect(modelLabel("claude", catalog)).toBe("Claude · online");
  });
  it("falls back to the id when the catalog does not list the model", () => {
    expect(modelLabel("gone-model", catalog)).toBe("gone-model");
  });
  it("is null when no model is known", () => {
    expect(modelLabel(null, catalog)).toBeNull();
    expect(modelLabel(undefined, catalog)).toBeNull();
    expect(modelLabel("", catalog)).toBeNull();
  });
});

describe("stepText (W3)", () => {
  it("shows how many documents were found", () => {
    expect(stepText({ kind: "documents", label: "Searched your documents", count: 3 })).toBe(
      "Searched your documents: 3 found",
    );
    expect(stepText({ kind: "documents", label: "Searched your documents" })).toBe("Searched your documents: 0 found");
  });
  it("shows a tool as its label, and '(not run)' when Lumogis refused the call", () => {
    expect(stepText({ kind: "tool", label: "Searched your files", ran: true })).toBe("Searched your files");
    expect(stepText({ kind: "tool", label: "Searched your files" })).toBe("Searched your files");
    expect(stepText({ kind: "tool", label: "Searched your files", ran: false })).toBe("Searched your files (not run)");
  });
});

describe("longChatState (W4)", () => {
  it("reads only history_share: none below 0.85, near from 0.85, over above 1", () => {
    expect(longChatState({ history_share: 0.84, history_dropped: 0 })).toBe("none");
    expect(longChatState({ history_share: 0.85, history_dropped: 0 })).toBe("near");
    expect(longChatState({ history_share: 1.0, history_dropped: 0 })).toBe("near");
    expect(longChatState({ history_share: 1.01, history_dropped: 0 })).toBe("over");
  });
  it("is not triggered by history_dropped alone", () => {
    expect(longChatState({ history_share: 0.2, history_dropped: 1 })).toBe("none");
    expect(longChatState({ history_share: 0, history_dropped: 40 })).toBe("none");
  });
  it("is none when there is no fit", () => {
    expect(longChatState(undefined)).toBe("none");
  });
  it("worseState keeps the more severe state", () => {
    expect(worseState("over", "near")).toBe("over");
    expect(worseState("near", "over")).toBe("over");
    expect(worseState("none", "near")).toBe("near");
    expect(worseState("near", "none")).toBe("near");
    expect(worseState("none", "none")).toBe("none");
  });
});

describe("answerRanWrite (LUM-1014)", () => {
  it("is true only for a write step that ran", () => {
    expect(answerRanWrite({ steps: [{ kind: "tool", label: "Sent an email", write: true, ran: true }] })).toBe(true);
    expect(answerRanWrite({ steps: [{ kind: "tool", label: "Sent an email", write: true, ran: false }] })).toBe(false);
    expect(answerRanWrite({ steps: [{ kind: "tool", label: "Looked up", write: false, ran: true }] })).toBe(false);
    expect(answerRanWrite({ steps: [{ kind: "documents", label: "Searched", count: 2 }] })).toBe(false);
    expect(answerRanWrite({ steps: null })).toBe(false);
    expect(answerRanWrite({})).toBe(false);
  });
});
