// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the pure helpers behind "how Lumogis answered" (LUM-1013): the model label,
// the step text and the long-chat rule. W2, W3, W4.
//
// LUM-976: the "(not run, needs approval)" step is checked here only. No Playwright spec:
// no chat tool that writes or reaches the internet ships, so the forced step could only
// come from a stubbed server, which would assert server-computed logic through the stub.
// The server side is covered by orchestrator/tests/test_loop_taint_gate.py.

import { describe, expect, it } from "vitest";

import type { ChatRoute } from "../../../src/api/chat";
import type { ModelDescriptor } from "../../../src/api/models";
import { answerLineText, answerRanWrite, longChatState, modelLabel, stepText, worseState } from "../../../src/features/chat/answerMeta";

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
  it("says a forced tool call needs approval (LUM-976), and does not call it a write that ran", () => {
    const forced = { kind: "tool" as const, label: "Used a connected tool", write: true, ran: false, needs_approval: true };
    expect(stepText(forced)).toBe("Used a connected tool (not run, needs approval)");
    expect(answerRanWrite({ steps: [forced] })).toBe(false);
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

describe("web steps (LUM-56)", () => {
  it("a searched step shows the query and how many pages were used", () => {
    expect(stepText({ kind: "web", label: "Searched the web", query: "next full moon", count: 3, ran: true })).toBe(
      'Searched the web for "next full moon": 3 used',
    );
    expect(stepText({ kind: "web", label: "Searched the web", query: "x", ran: true })).toBe('Searched the web for "x": 0 used');
  });

  it("the other ran labels get the query after 'web'", () => {
    expect(stepText({ kind: "web", label: "Searched the web: nothing found", query: "q", count: 0, ran: true })).toBe(
      'Searched the web for "q": nothing found',
    );
    expect(stepText({ kind: "web", label: "Searched the web: results not used", query: "q", count: 0, ran: true })).toBe(
      'Searched the web for "q": results not used',
    );
  });

  it("a step that did not run keeps its label, with the query in brackets only when there is one", () => {
    expect(stepText({ kind: "web", label: "Web search is off", ran: false })).toBe("Web search is off");
    expect(stepText({ kind: "web", label: "Search engines did not answer", query: "q", ran: false })).toBe(
      'Search engines did not answer ("q")',
    );
    expect(stepText({ kind: "web", label: "Did not search: the search words looked private", ran: false })).toBe(
      "Did not search: the search words looked private",
    );
  });

  it("the answer line counts web pages beside the files", () => {
    const route: ChatRoute = { path: "local", auto: true, model: "m", reasons: [], kept_local_sent: false };
    const line = (counts: { yours: number; household: number; other: number; web: number }) =>
      answerLineText(route, "m", [], counts)?.text;
    expect(line({ yours: 2, household: 0, other: 0, web: 3 })).toBe("At home · used 2 of yours and 3 web pages");
    expect(line({ yours: 0, household: 0, other: 0, web: 1 })).toBe("At home · used 1 web page");
    expect(line({ yours: 0, household: 0, other: 2, web: 2 })).toBe("At home · looked at 2 files and 2 web pages");
    expect(line({ yours: 0, household: 0, other: 0, web: 0 })).toBe("At home");
  });
});
