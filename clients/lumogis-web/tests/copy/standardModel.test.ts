// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1085: the words about the standard model, for every reason and state.

import { describe, expect, it } from "vitest";

import {
  checkReasonLine,
  describeStandardModel,
  type StandardModelStatus,
} from "../../src/copy/standardModel";

const GIB = 2 ** 30;

function status(over: Partial<StandardModelStatus> = {}): StandardModelStatus {
  return {
    model_id: null,
    label: null,
    source: "first_run",
    reason: "no_card",
    notice: "none",
    check_reason: "no_card",
    memory_bytes: 16 * GIB,
    card_too_small: false,
    gemma_installed: false,
    ...over,
  };
}

const onGemma = (over: Partial<StandardModelStatus> = {}) =>
  status({ model_id: "gemma-standard", label: "Gemma 4 12B", source: "admin", notice: null, ...over });

describe("checkReasonLine", () => {
  it("words every reason, with the memory Lumogis can use", () => {
    expect(checkReasonLine("memory", 15.5 * GIB)).toBe(
      "The standard model needs 32 GB of memory. Lumogis can use 16 GB here.",
    );
    expect(checkReasonLine("memory", null)).toBe("The standard model needs 32 GB of memory.");
    expect(checkReasonLine("no_card", null)).toBe(
      "The standard model needs an NVIDIA graphics card with at least 8 GB (12 GB is better), switched on for Lumogis.",
    );
    expect(checkReasonLine("ollama_elsewhere", null)).toBe(
      "Ollama runs outside Lumogis, so Lumogis can't check that computer.",
    );
    expect(checkReasonLine("ok", 32 * GIB)).toBeNull();
  });
});

describe("describeStandardModel", () => {
  it("without a standard: says so, with the check and the Gemma offer", () => {
    const v = describeStandardModel(status());
    expect(v).toMatchObject({
      isGemma: false,
      currentLine: "This home has no standard model.",
      chatLocalLine: null,
      gemmaInstalled: false,
      chatDefault: null,
      slowLines: [],
      cardLine: null,
    });
    expect(v.checkLines).toEqual([checkReasonLine("no_card", null)]);
  });

  it("names the local model chat uses instead", () => {
    expect(describeStandardModel(status({ chat_local_label: "Qwen" })).chatLocalLine).toBe("Chat uses Qwen.");
    expect(describeStandardModel(onGemma({ chat_local_label: "Qwen" })).chatLocalLine).toBeNull();
  });

  it("a computer that passes says so", () => {
    const v = describeStandardModel(status({ source: "existing", check_reason: "ok" }));
    expect(v.checkLines).toEqual(["This computer can run the standard model."]);
  });

  it("says when the .env list decides the downloads", () => {
    const v = describeStandardModel(status({ source: "operator", check_reason: "ok" }));
    expect(v.checkLines).toEqual([
      "This computer can run the standard model.",
      "The model list in .env (OLLAMA_EXTRA_MODELS) decides which models Lumogis downloads.",
    ]);
  });

  it("on Gemma: names it, and another default if one decides", () => {
    const v = describeStandardModel(onGemma({ gemma_installed: null, chat_default_label: "Qwen" }));
    expect(v).toMatchObject({
      isGemma: true,
      currentLine: "The standard model is Gemma 4 12B.",
      gemmaInstalled: null,
      chatDefault: "Qwen",
    });
    expect(v.checkLines).toEqual([]);
  });

  it("ignores another default without a standard", () => {
    expect(describeStandardModel(status({ chat_default_label: "Qwen" })).chatDefault).toBeNull();
  });

  it("slow: title, reason and what happens", () => {
    const v = describeStandardModel(onGemma({ notice: "slow" }));
    expect(v.slowLines).toEqual([
      "Gemma 4 12B needs more than this computer has now",
      checkReasonLine("no_card", null),
      "Answers can be very slow or fail.",
    ]);
  });

  it("card too small: how much fit", () => {
    const v = describeStandardModel(onGemma({ on_card_bytes: 3.2 * GIB, card_too_small: true }));
    expect(v.cardLine).toBe(
      "Only 3.2 GB of the model fit on the graphics card, so answers are slow. It needs a card with at least 8 GB.",
    );
  });
});
