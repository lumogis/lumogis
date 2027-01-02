// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Vitest unit — the pure helpers of a temporary chat's thread (LUM-1014).

import { describe, expect, it } from "vitest";

import { MAX_WIRE_MESSAGES, type InFlightTurn } from "../../../src/features/chat/chatTurn";
import { historyFromHome, splitForReplace, toExportMessages, wireHistory } from "../../../src/features/chat/temporaryThread";

function turn(id: string, state: InFlightTurn["state"], text: string, over: Partial<InFlightTurn> = {}): InFlightTurn {
  return {
    userMessageId: id,
    assistantMessageId: null,
    question: `q-${id}`,
    text,
    state,
    sources: [],
    createdAt: 1,
    ...over,
  };
}

describe("historyFromHome: what a model here wrote under Core's name", () => {
  const core = {
    model: "Lumogis",
    route: { path: "local" as const, auto: true, model: "Lumogis", reasons: [], kept_local_sent: false },
  };
  const step = (tool: string) => [{ kind: "tool" as const, label: "x", tool }];

  it.each([
    ["a prepared card", { proposal: {} as InFlightTurn["proposal"] }, true],
    ["words about a text that was read", { steps: step("notes") }, true],
    ["a list line", { steps: step("lists") }, false],
    ["a plain line", {}, false],
  ])("%s", (_what, over, expected) => {
    expect(historyFromHome([turn("1", "complete", "done", { ...core, ...over })])).toBe(expected);
  });
});

describe("wireHistory", () => {
  it("includes finished answers, and stopped ones that have text, in order", () => {
    const h = wireHistory([turn("1", "complete", "a1"), turn("2", "aborted", "partial")]);
    expect(h).toEqual([
      { role: "user", content: "q-1" },
      { role: "assistant", content: "a1" },
      { role: "user", content: "q-2" },
      { role: "assistant", content: "partial" },
    ]);
  });

  it("leaves out error, unsent, streaming and blank answers", () => {
    const h = wireHistory([
      turn("1", "error", "half"),
      turn("2", "unsent", ""),
      turn("3", "streaming", "so far"),
      turn("4", "aborted", "  "),
      turn("5", "complete", "ok"),
    ]);
    expect(h.map((m) => m.content)).toEqual(["q-5", "ok"]);
  });

  it("keeps the newest MAX_WIRE_MESSAGES - 1 entries", () => {
    const turns = Array.from({ length: MAX_WIRE_MESSAGES }, (_, i) => turn(String(i), "complete", `a${i}`));
    const h = wireHistory(turns);
    expect(h).toHaveLength(MAX_WIRE_MESSAGES - 1);
    expect(h.at(-1)!.content).toBe(`a${MAX_WIRE_MESSAGES - 1}`);
  });
});

describe("splitForReplace", () => {
  const t = [turn("1", "complete", "a"), turn("2", "complete", "b"), turn("3", "complete", "c")];
  it("splits at the first, a middle and the last turn", () => {
    expect(splitForReplace(t, "1")).toEqual({ kept: [], replaced: t });
    expect(splitForReplace(t, "2").kept.map((x) => x.userMessageId)).toEqual(["1"]);
    expect(splitForReplace(t, "2").replaced.map((x) => x.userMessageId)).toEqual(["2", "3"]);
    expect(splitForReplace(t, "3").replaced.map((x) => x.userMessageId)).toEqual(["3"]);
  });
  it("replaces nothing for an unknown id", () => {
    expect(splitForReplace(t, "zzz").replaced).toEqual([]);
  });
});

describe("toExportMessages", () => {
  it("exports aborted as stopped, sources by name with pages, and an unsent turn's question only", () => {
    const out = toExportMessages([
      turn("1", "aborted", "part", {
        model: "llama",
        sources: [{ name: "a.pdf", documentId: 1, snippet: "SECRET", pages: [3] }],
      }),
      turn("2", "unsent", ""),
    ]);
    expect(out.map((m) => m.role)).toEqual(["user", "assistant", "user"]);
    expect(out[1]).toMatchObject({ status: "stopped", sources: ["a.pdf (p. 3)"], model: "llama" });
    expect(JSON.stringify(out)).not.toContain("SECRET");
  });
});
