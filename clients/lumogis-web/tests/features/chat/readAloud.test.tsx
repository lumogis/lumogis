// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AnswerText } from "../../../src/features/chat/AnswerText";
import { chunkForSpeech, pickLocalVoice, speechTextFrom } from "../../../src/features/chat/readAloud";

const voice = (name: string, lang: string, localService: boolean, isDefault = false): SpeechSynthesisVoice =>
  ({ name, lang, localService, default: isDefault, voiceURI: name }) as SpeechSynthesisVoice;

describe("pickLocalVoice", () => {
  it("never returns a remote voice", () => {
    const remote = voice("cloud", "en-US", false, true);
    const local = voice("de", "de-DE", true);
    expect(pickLocalVoice([remote, local], "en-US")).toBe(local);
  });

  it("prefers a local voice in the device language", () => {
    const de = voice("de", "de-DE", true);
    const gb = voice("gb", "en-GB", true);
    expect(pickLocalVoice([de, gb], "en-US")).toBe(gb);
  });

  it("prefers the local default among non-matching voices", () => {
    const fr = voice("fr", "fr-FR", true);
    const de = voice("de", "de-DE", true, true);
    expect(pickLocalVoice([fr, de], "ja")).toBe(de);
  });

  it("returns null when no voice is local", () => {
    expect(pickLocalVoice([voice("a", "en-US", false), voice("b", "de-DE", false)], "en-US")).toBeNull();
  });
});

describe("chunkForSpeech", () => {
  it("keeps chunks at or under max", () => {
    const text = Array.from({ length: 40 }, (_, i) => `This is sentence number ${i + 1}.`).join(" ");
    const chunks = chunkForSpeech(text, 200);
    expect(chunks.length).toBeGreaterThan(1);
    expect(chunks.every((c) => c.length <= 200)).toBe(true);
    expect(chunks.join(" ")).toBe(text);
  });

  it("hard-cuts a long word", () => {
    expect(chunkForSpeech("x".repeat(450), 200).map((c) => c.length)).toEqual([200, 200, 50]);
  });

  it("returns nothing for empty text", () => {
    expect(chunkForSpeech("  \n ")).toEqual([]);
  });
});

describe("speechTextFrom", () => {
  it("skips code", () => {
    const { container } = render(<AnswerText text={"Hello there.\n\n```js\nconst secret = 1;\n```\n"} />);
    const text = speechTextFrom(container.firstElementChild as HTMLElement);
    expect(text).toContain("Hello there.");
    expect(text).toContain("Code block.");
    expect(text).not.toContain("secret");
    expect(text).not.toContain("Copy code");
  });
});
