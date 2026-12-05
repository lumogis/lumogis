// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { notifyError } from "../../../src/copy/feedback";
import {
  READ_ALOUD_FAILED_COPY,
  stopReadAloud,
  useLocalVoiceAvailable,
  useReadAloud,
} from "../../../src/features/chat/useReadAloud";

vi.mock("../../../src/copy/feedback", () => ({ notifyError: vi.fn() }));

const voice = (name: string, localService: boolean): SpeechSynthesisVoice =>
  ({ name, lang: "en-GB", localService, default: false, voiceURI: name }) as SpeechSynthesisVoice;

class FakeUtterance {
  voice: SpeechSynthesisVoice | null = null;
  lang = "";
  onend: (() => void) | null = null;
  onerror: ((e: { error: string }) => void) | null = null;
  constructor(public text: string) {}
}

interface Fake {
  voices: SpeechSynthesisVoice[];
  spoken: FakeUtterance[];
  cancel: ReturnType<typeof vi.fn>;
  listeners: Map<string, () => void>;
}

function install(voices: SpeechSynthesisVoice[]): Fake {
  const fake: Fake = { voices, spoken: [], cancel: vi.fn(), listeners: new Map() };
  const synth = {
    getVoices: () => fake.voices,
    speak: (u: FakeUtterance) => fake.spoken.push(u),
    cancel: fake.cancel,
    addEventListener: (n: string, l: () => void) => fake.listeners.set(n, l),
    removeEventListener: (n: string) => fake.listeners.delete(n),
  };
  Object.defineProperty(window, "speechSynthesis", { value: synth, configurable: true });
  Object.defineProperty(globalThis, "SpeechSynthesisUtterance", { value: FakeUtterance, configurable: true });
  return fake;
}

function answerEl(text: string): HTMLElement {
  const el = document.createElement("div");
  el.innerHTML = `<p>${text}</p>`;
  return el;
}

beforeEach(() => vi.mocked(notifyError).mockClear());
afterEach(() => {
  stopReadAloud();
  Reflect.deleteProperty(window, "speechSynthesis");
});

describe("useReadAloud", () => {
  it("pins a local voice on every utterance", () => {
    const local = voice("local", true);
    const fake = install([voice("remote", false), local]);
    const { result } = renderHook(() => useReadAloud("a"));
    act(() => result.current.start(answerEl("One. Two. Three.")));
    expect(fake.spoken.length).toBeGreaterThan(0);
    expect(fake.spoken.every((u) => u.voice === local && u.lang === local.lang)).toBe(true);
    expect(result.current.speaking).toBe(true);
  });

  it("starting a second answer stops the first", () => {
    const fake = install([voice("local", true)]);
    const a = renderHook(() => useReadAloud("a"));
    const b = renderHook(() => useReadAloud("b"));
    act(() => a.result.current.start(answerEl("First.")));
    expect(a.result.current.speaking).toBe(true);
    act(() => b.result.current.start(answerEl("Second.")));
    expect(fake.cancel).toHaveBeenCalled();
    expect(a.result.current.speaking).toBe(false);
    expect(b.result.current.speaking).toBe(true);
  });

  it("useLocalVoiceAvailable updates on voiceschanged", () => {
    const fake = install([]);
    const { result } = renderHook(() => useLocalVoiceAvailable());
    expect(result.current).toBe(false);
    fake.voices = [voice("local", true)];
    act(() => fake.listeners.get("voiceschanged")?.());
    expect(result.current).toBe(true);
  });

  it("no speechSynthesis means unavailable", () => {
    const { result } = renderHook(() => useLocalVoiceAvailable());
    expect(result.current).toBe(false);
  });

  it("stopReadAloud cancels and clears", () => {
    const fake = install([voice("local", true)]);
    const { result } = renderHook(() => useReadAloud("a"));
    act(() => result.current.start(answerEl("Hello.")));
    fake.cancel.mockClear();
    act(() => stopReadAloud());
    expect(fake.cancel).toHaveBeenCalled();
    expect(result.current.speaking).toBe(false);
  });

  it("an utterance error toasts once and goes idle; our own cancel does not toast", () => {
    const fake = install([voice("local", true)]);
    const { result } = renderHook(() => useReadAloud("a"));
    const long = `${"A sentence that fills the line nicely. ".repeat(12)}`;
    act(() => result.current.start(answerEl(long)));
    expect(fake.spoken.length).toBeGreaterThan(1);
    act(() => fake.spoken[0]!.onerror?.({ error: "synthesis-failed" }));
    act(() => fake.spoken[1]!.onerror?.({ error: "synthesis-failed" }));
    expect(notifyError).toHaveBeenCalledTimes(1);
    expect(notifyError).toHaveBeenCalledWith(expect.objectContaining({ message: READ_ALOUD_FAILED_COPY }));
    expect(result.current.speaking).toBe(false);

    vi.mocked(notifyError).mockClear();
    act(() => result.current.start(answerEl("Again.")));
    act(() => fake.spoken.at(-1)!.onerror?.({ error: "interrupted" }));
    expect(notifyError).not.toHaveBeenCalled();
  });

  it("start with no local voice left toasts and speaks nothing", () => {
    const fake = install([voice("remote", false)]);
    const { result } = renderHook(() => useReadAloud("a"));
    act(() => result.current.start(answerEl("Hello.")));
    expect(fake.spoken).toHaveLength(0);
    expect(notifyError).toHaveBeenCalledTimes(1);
  });

  it("an answer that unmounts stops its own reading", () => {
    const fake = install([voice("local", true)]);
    const { result, unmount } = renderHook(() => useReadAloud("a"));
    act(() => result.current.start(answerEl("Hello.")));
    fake.cancel.mockClear();
    unmount();
    expect(fake.cancel).toHaveBeenCalled();
  });

  it("another answer's unmount does not stop this one", () => {
    const fake = install([voice("local", true)]);
    const a = renderHook(() => useReadAloud("a"));
    const b = renderHook(() => useReadAloud("b"));
    act(() => a.result.current.start(answerEl("Hello.")));
    fake.cancel.mockClear();
    b.unmount();
    expect(fake.cancel).not.toHaveBeenCalled();
    expect(a.result.current.speaking).toBe(true);
  });
});
