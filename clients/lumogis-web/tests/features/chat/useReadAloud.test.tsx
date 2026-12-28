// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { speakText } from "../../../src/api/voice";

import { notifyError } from "../../../src/copy/feedback";
import {
  READ_ALOUD_FAILED_COPY,
  stopReadAloud,
  setVoiceModeStop,
  useLocalVoiceAvailable,
  useReadAloud,
} from "../../../src/features/chat/useReadAloud";

vi.mock("../../../src/copy/feedback", () => ({ notifyError: vi.fn() }));
vi.mock("../../../src/api/voice", () => ({ speakText: vi.fn() }));

const NO_HOME = { client: {} as never, homeVoice: false };
const WITH_HOME = { client: {} as never, homeVoice: true };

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
    const { result } = renderHook(() => useReadAloud("a", NO_HOME));
    act(() => result.current.start(answerEl("One. Two. Three.")));
    expect(fake.spoken.length).toBeGreaterThan(0);
    expect(fake.spoken.every((u) => u.voice === local && u.lang === local.lang)).toBe(true);
    expect(result.current.speaking).toBe(true);
  });

  it("starting a second answer stops the first", () => {
    const fake = install([voice("local", true)]);
    const a = renderHook(() => useReadAloud("a", NO_HOME));
    const b = renderHook(() => useReadAloud("b", NO_HOME));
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
    const { result } = renderHook(() => useReadAloud("a", NO_HOME));
    act(() => result.current.start(answerEl("Hello.")));
    fake.cancel.mockClear();
    act(() => stopReadAloud());
    expect(fake.cancel).toHaveBeenCalled();
    expect(result.current.speaking).toBe(false);
  });

  it("an utterance error toasts once and goes idle; our own cancel does not toast", () => {
    const fake = install([voice("local", true)]);
    const { result } = renderHook(() => useReadAloud("a", NO_HOME));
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
    const { result } = renderHook(() => useReadAloud("a", NO_HOME));
    act(() => result.current.start(answerEl("Hello.")));
    expect(fake.spoken).toHaveLength(0);
    expect(notifyError).toHaveBeenCalledTimes(1);
  });

  it("an answer that unmounts stops its own reading", () => {
    const fake = install([voice("local", true)]);
    const { result, unmount } = renderHook(() => useReadAloud("a", NO_HOME));
    act(() => result.current.start(answerEl("Hello.")));
    fake.cancel.mockClear();
    unmount();
    expect(fake.cancel).toHaveBeenCalled();
  });

  it("another answer's unmount does not stop this one", () => {
    const fake = install([voice("local", true)]);
    const a = renderHook(() => useReadAloud("a", NO_HOME));
    const b = renderHook(() => useReadAloud("b", NO_HOME));
    act(() => a.result.current.start(answerEl("Hello.")));
    fake.cancel.mockClear();
    b.unmount();
    expect(fake.cancel).not.toHaveBeenCalled();
    expect(a.result.current.speaking).toBe(true);
  });
});

describe("useReadAloud — the household's voice (LUM-1042)", () => {
  class FakeAudioContext {
    currentTime = 0;
    destination = {};
    resume = vi.fn(async () => undefined);
    close = vi.fn(async () => undefined);
    decodeAudioData = vi.fn(async () => ({ duration: 1 }) as AudioBuffer);
    createBufferSource() {
      const src = {
        buffer: null as AudioBuffer | null,
        onended: null as (() => void) | null,
        connect: vi.fn(),
        start: vi.fn(() => setTimeout(() => src.onended?.(), 0)),
        stop: vi.fn(),
      };
      return src;
    }
  }

  beforeEach(() => {
    (speakText as ReturnType<typeof vi.fn>).mockReset();
    (speakText as ReturnType<typeof vi.fn>).mockResolvedValue(new ArrayBuffer(4));
    (window as unknown as { AudioContext: unknown }).AudioContext = FakeAudioContext;
  });
  afterEach(() => {
    Reflect.deleteProperty(window, "AudioContext");
    setVoiceModeStop(null);
  });

  it("speaks through the home voice when the device has no on-device voice", async () => {
    install([voice("remote", false)]);
    const { result } = renderHook(() => useReadAloud("a", WITH_HOME));
    act(() => result.current.start(answerEl("One sentence here. Two sentences here.")));
    await vi.waitFor(() => expect(speakText).toHaveBeenCalled());
    expect(result.current.speaking).toBe(true);
  });

  it("works with no speechSynthesis at all", async () => {
    Reflect.deleteProperty(window, "speechSynthesis");
    const { result } = renderHook(() => useReadAloud("a", WITH_HOME));
    act(() => result.current.start(answerEl("Only the household voice is left.")));
    await vi.waitFor(() => expect(speakText).toHaveBeenCalledTimes(1));
  });

  it("leaves Read aloud exactly as it was when the device has an on-device voice", () => {
    const fake = install([voice("local", true)]);
    const { result } = renderHook(() => useReadAloud("a", WITH_HOME));
    act(() => result.current.start(answerEl("One. Two.")));
    expect(fake.spoken.length).toBeGreaterThan(0);
    expect(speakText).not.toHaveBeenCalled();
  });

  it("stopReadAloud() aborts the sentence being fetched", async () => {
    let seen: AbortSignal | undefined;
    (speakText as ReturnType<typeof vi.fn>).mockImplementation(
      (_c: unknown, _t: string, signal: AbortSignal) =>
        new Promise((_resolve, reject) => {
          seen = signal;
          signal.addEventListener("abort", () => reject(new Error("aborted")));
        }),
    );
    install([]);
    const { result } = renderHook(() => useReadAloud("a", WITH_HOME));
    act(() => result.current.start(answerEl("A sentence that never finishes loading.")));
    await vi.waitFor(() => expect(seen).toBeDefined());
    act(() => stopReadAloud());
    expect(seen?.aborted).toBe(true);
    expect(result.current.speaking).toBe(false);
  });

  it("starting Read aloud closes voice mode first (one player)", () => {
    install([voice("local", true)]);
    const closeVoice = vi.fn();
    setVoiceModeStop(closeVoice);
    const { result } = renderHook(() => useReadAloud("a", NO_HOME));
    act(() => result.current.start(answerEl("One. Two.")));
    expect(closeVoice).toHaveBeenCalledTimes(1);
  });
});
