// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { speakText, transcribeVoice } from "../../../src/api/voice";
import { MIC_REFUSED_MSG } from "../../../src/hooks/useAudioRecorder";
import { VOICE_MIC_PAUSED, VOICE_UNAVAILABLE } from "../../../src/copy/voice";
import { createBrowserAudio } from "../../../src/features/voice/browserCapture";
import { useVoiceMode } from "../../../src/features/voice/useVoiceMode";
import { FakeTrack, installAudioStubs, type AudioStubs } from "../../helpers/audioStubs";

vi.mock("../../../src/features/voice/workletUrl", () => ({ default: "/assets/mock.worklet.js" }));
vi.mock("../../../src/api/voice", async (actual) => ({
  ...(await actual<typeof import("../../../src/api/voice")>()),
  transcribeVoice: vi.fn(async () => ({ text: "What is in the freezer?" })),
  speakText: vi.fn(async () => new ArrayBuffer(4)),
}));

let stubs: AudioStubs;
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  stubs = installAudioStubs();
  vi.mocked(transcribeVoice).mockClear();
  vi.mocked(speakText).mockClear();
});
afterEach(() => {
  stubs.uninstall();
  vi.useRealTimers();
});

function mount(homeVoice = false) {
  const send = vi.fn(async () => undefined);
  const stopAnswer = vi.fn();
  const hook = renderHook(() => useVoiceMode({ client: {} as never, send, stopAnswer, homeVoice }));
  return { hook, send, stopAnswer };
}

async function open(h: ReturnType<typeof mount>): Promise<void> {
  await act(async () => {
    h.hook.result.current.open();
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("useVoiceMode", () => {
  it("is supported on a secure page with a microphone and a worklet, and not otherwise", () => {
    expect(mount().hook.result.current.supported).toBe(true);
    stubs.uninstall();
    stubs = installAudioStubs({ secure: false });
    expect(mount().hook.result.current.supported).toBe(false);
  });

  it("opens ONE audio context, asks for echo cancellation, noise suppression and gain control, and loads the worklet", async () => {
    const h = mount();
    await open(h);
    expect(stubs.contexts).toHaveLength(1);
    expect(stubs.getUserMedia).toHaveBeenCalledWith({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    expect(stubs.addModule).toHaveBeenCalledWith("/assets/mock.worklet.js");
    expect(h.hook.result.current.snapshot.state).toBe("listening");
    expect(h.hook.result.current.isOpen).toBe(true);
  });

  it("close() releases the microphone and the context, and does not stop the answer", async () => {
    const h = mount();
    await open(h);
    act(() => h.hook.result.current.close());
    expect(stubs.tracks[0]?.stopped).toBe(true);
    expect(stubs.contexts[0]?.close).toHaveBeenCalled();
    expect(h.stopAnswer).not.toHaveBeenCalled();
    expect(h.hook.result.current.isOpen).toBe(false);
  });

  it("a hidden page closes voice mode and releases the microphone", async () => {
    const h = mount();
    await open(h);
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    expect(stubs.tracks[0]?.stopped).toBe(true);
    expect(h.hook.result.current.isOpen).toBe(false);
  });

  it("a refused microphone shows the recorder's refusal line", async () => {
    stubs.getUserMedia.mockRejectedValueOnce(new DOMException("no", "NotAllowedError"));
    const h = mount();
    await open(h);
    expect(h.hook.result.current.snapshot).toMatchObject({ state: "error", error: MIC_REFUSED_MSG, fatal: true });
  });

  it("a worklet that does not load says Talk is not available in this browser", async () => {
    stubs.addModule.mockRejectedValueOnce(new Error("blocked"));
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const h = mount();
    await open(h);
    expect(h.hook.result.current.snapshot.error).toBe(VOICE_UNAVAILABLE);
  });

  it("closing while the permission prompt is open leaves no microphone on", async () => {
    let grant!: (s: MediaStream) => void;
    stubs.getUserMedia.mockImplementationOnce(
      () =>
        new Promise<MediaStream>((resolve) => {
          grant = resolve;
        }),
    );
    const h = mount();
    act(() => h.hook.result.current.open());
    act(() => h.hook.result.current.close());
    const track = new FakeTrack();
    await act(async () => {
      grant({ getTracks: () => [track], getAudioTracks: () => [track] } as unknown as MediaStream);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(track.stopped).toBe(true);
    expect(h.hook.result.current.isOpen).toBe(false);
  });

  it("another app taking the microphone (the track ends) closes it with the paused-microphone line", async () => {
    const h = mount();
    await open(h);
    act(() => stubs.tracks[0]?.fire("ended"));
    expect(h.hook.result.current.snapshot).toMatchObject({ state: "error", error: VOICE_MIC_PAUSED });
    expect(stubs.tracks[0]?.stopped).toBe(true);
  });

  it("a paused audio context gets one resume, then closes when it stays paused", async () => {
    const h = mount();
    await open(h);
    const ctx = stubs.contexts[0]!;
    ctx.state = "suspended";
    act(() => ctx.onstatechange?.());
    expect(ctx.resume).toHaveBeenCalledTimes(2); // once at open, once on the state change
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    expect(h.hook.result.current.snapshot).toMatchObject({ state: "error", error: VOICE_MIC_PAUSED });
  });

  it("an audio context that recovers within the second is left open", async () => {
    const h = mount();
    await open(h);
    const ctx = stubs.contexts[0]!;
    ctx.state = "suspended";
    act(() => ctx.onstatechange?.());
    ctx.state = "running";
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    expect(h.hook.result.current.snapshot.state).toBe("listening");
  });

  it("frames from the worklet reach the loop", async () => {
    const h = mount();
    await open(h);
    act(() => stubs.nodes[0]?.post(0.05, 320, 0));
    act(() => stubs.nodes[0]?.post(0.05, 320, 960)); // two frames missing in between
    expect(h.hook.result.current.snapshot.debug.droppedFrames).toBe(2);
  });
});

describe("useVoiceMode — waking the speech engine", () => {
  const settle = () =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

  it("sends half a second of silence and one word at each opening, and nothing comes of it", async () => {
    const h = mount(true);
    await open(h);
    act(() => h.hook.result.current.open()); // already open
    await settle();
    expect(transcribeVoice).toHaveBeenCalledTimes(1);
    const clip = vi.mocked(transcribeVoice).mock.calls[0]![1];
    expect(clip.type).toBe("audio/wav");
    expect(clip.size).toBe(44 + 16000); // 0.5 s at 16 kHz, 16-bit
    expect(speakText).toHaveBeenCalledTimes(1);
    expect(vi.mocked(speakText).mock.calls[0]![1]).toBe("Hello.");
    expect(h.send).not.toHaveBeenCalled();
    expect(h.hook.result.current.snapshot).toMatchObject({ state: "listening", transcript: "", answerText: "" });
    expect(stubs.contexts[0]!.decodeAudioData).not.toHaveBeenCalled();
    act(() => h.hook.result.current.close());
    await open(h);
    expect(transcribeVoice).toHaveBeenCalledTimes(2);
  });

  it("without a home voice wakes only the transcription", async () => {
    const h = mount();
    await open(h);
    expect(transcribeVoice).toHaveBeenCalledTimes(1);
    expect(speakText).not.toHaveBeenCalled();
  });

  it("a waking request that fails changes nothing", async () => {
    vi.mocked(transcribeVoice).mockRejectedValueOnce(new Error("429"));
    vi.mocked(speakText).mockRejectedValueOnce(new Error("tts_model_missing"));
    const h = mount(true);
    await open(h);
    await settle();
    expect(h.hook.result.current.snapshot).toMatchObject({
      state: "listening",
      error: null,
      notice: null,
      mode: "home",
    });
  });

  it("End aborts the waking requests", async () => {
    const h = mount(true);
    await open(h);
    const signals = [
      vi.mocked(transcribeVoice).mock.calls[0]![2]!.signal!,
      vi.mocked(speakText).mock.calls[0]![2]!,
    ];
    expect(signals.map((s) => s.aborted)).toEqual([false, false]);
    act(() => h.hook.result.current.close());
    expect(signals.map((s) => s.aborted)).toEqual([true, true]);
  });
});

const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 27_0 like Mac OS X) Safari/604";
const CONSTRAINTS = { audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } };

const streamOf = (t: FakeTrack) =>
  ({ getTracks: () => [t], getAudioTracks: () => [t] }) as unknown as MediaStream;

/** The next `getUserMedia` waits until the test grants or refuses it. */
function pendingMic() {
  const track = new FakeTrack();
  let grant!: () => void;
  let refuse!: () => void;
  stubs.getUserMedia.mockImplementationOnce(
    () =>
      new Promise<MediaStream>((resolve, reject) => {
        grant = () => resolve(streamOf(track));
        refuse = () => reject(new DOMException("no", "NotAllowedError"));
      }),
  );
  return { track, grant: () => grant(), refuse: () => refuse() };
}

const settle = () =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });

/** Say a question into the worklet; the mocked transcript then goes out as a chat turn. */
async function ask(): Promise<void> {
  const node = stubs.nodes.at(-1)!;
  let at = 0;
  act(() => {
    for (const [rms, ms] of [[0.001, 1000], [0.3, 800], [0.001, 1000]] as const) {
      for (let t = 0; t < ms; t += 20) node.post(rms, 320, (at += 320));
    }
  });
  await settle();
}

describe("useVoiceMode on an iPhone", () => {
  beforeEach(() => {
    stubs.uninstall();
    stubs = installAudioStubs({ audioSession: true });
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue(IPHONE);
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  async function thinking() {
    const h = mount();
    await open(h);
    await ask();
    expect(h.send).toHaveBeenCalledTimes(1);
    expect(h.hook.result.current.snapshot.state).toBe("thinking");
    return h;
  }

  const interrupt = async (h: ReturnType<typeof mount>) => {
    act(() => h.hook.result.current.interrupt());
    await settle();
  };

  it("closes the microphone once the question is sent, and plays as 'playback'", async () => {
    await thinking();
    expect(stubs.tracks[0]?.stopped).toBe(true);
    expect(stubs.getUserMedia).toHaveBeenCalledTimes(1);
    expect(stubs.audioSession.type).toBe("playback");
  });

  it("closing it twice does it once", async () => {
    const onMic = vi.fn();
    const { capture } = createBrowserAudio({ releaseMic: true });
    await capture.open({ onFrame: vi.fn(), onEnded: vi.fn(), onMic });
    capture.setTrackEnabled(false);
    capture.setTrackEnabled(false);
    expect(onMic.mock.calls).toEqual([[false]]);
    capture.close();
  });

  it("opens it again into the same worklet, and listens to the new track only", async () => {
    const h = await thinking();
    const pending = pendingMic();
    await interrupt(h);
    expect(stubs.getUserMedia).toHaveBeenLastCalledWith(CONSTRAINTS);
    expect(stubs.audioSession.type).toBe("play-and-record");
    expect(h.hook.result.current.snapshot).toMatchObject({ state: "listening", micReady: false });
    await act(async () => pending.grant());
    await settle();
    expect(h.hook.result.current.snapshot.micReady).toBe(true);
    const ctx = stubs.contexts[0]!;
    const [first, second] = ctx.createMediaStreamSource.mock.results.map((r) => r.value);
    expect((ctx.createMediaStreamSource.mock.calls[1] as unknown as MediaStream[])[0]!.getTracks()[0]).toBe(
      pending.track,
    );
    expect(second.connect).toHaveBeenCalledWith(stubs.nodes[0]);
    expect(first.disconnect).toHaveBeenCalled();
    act(() => stubs.tracks[0]?.fire("ended"));
    expect(h.hook.result.current.snapshot.state).toBe("listening");
    act(() => pending.track.fire("ended"));
    expect(h.hook.result.current.snapshot).toMatchObject({ state: "error", error: VOICE_MIC_PAUSED });
  });

  it("End while it reopens: the late microphone is stopped at once", async () => {
    const h = await thinking();
    const pending = pendingMic();
    await interrupt(h);
    act(() => h.hook.result.current.close());
    await act(async () => pending.grant());
    await settle();
    expect(pending.track.stopped).toBe(true);
    expect(stubs.audioSession.type).toBe("auto");
    expect(stubs.contexts[0]!.createMediaStreamSource).toHaveBeenCalledTimes(1);
  });

  it("a late refusal of an earlier opening leaves a newer session's audio session alone", async () => {
    const early = pendingMic();
    const h = mount();
    act(() => h.hook.result.current.open());
    act(() => h.hook.result.current.close());
    await open(h);
    await ask();
    expect(stubs.audioSession.type).toBe("playback");
    await act(async () => early.refuse());
    await settle();
    expect(stubs.audioSession.type).toBe("playback");
  });

  it("a refused reopen closes Talk with the paused-microphone line", async () => {
    const h = await thinking();
    stubs.getUserMedia.mockRejectedValueOnce(new DOMException("no", "NotAllowedError"));
    await interrupt(h);
    expect(h.hook.result.current.snapshot).toMatchObject({
      state: "error",
      error: VOICE_MIC_PAUSED,
      fatal: true,
    });
  });

  it("a late refusal of a reopening that is no longer wanted does not close Talk", async () => {
    const onEnded = vi.fn();
    const { capture } = createBrowserAudio({ releaseMic: true });
    await capture.open({ onFrame: vi.fn(), onEnded, onMic: vi.fn() });
    capture.setTrackEnabled(false);
    let refuse!: (e: unknown) => void;
    stubs.getUserMedia.mockImplementationOnce(() => new Promise((_, reject) => (refuse = reject)));
    capture.setTrackEnabled(true);
    capture.setTrackEnabled(false);
    refuse(new DOMException("no", "NotAllowedError"));
    await settle();
    expect(onEnded).not.toHaveBeenCalled();
    capture.close();
  });

  it("only the latest of several pending reopenings is used", async () => {
    const onMic = vi.fn();
    const { capture } = createBrowserAudio({ releaseMic: true });
    await capture.open({ onFrame: vi.fn(), onEnded: vi.fn(), onMic });
    const ctx = stubs.contexts[0]!;
    capture.setTrackEnabled(false);
    const a = pendingMic();
    capture.setTrackEnabled(true);
    capture.setTrackEnabled(false);
    a.grant();
    await settle();
    expect(a.track.stopped).toBe(true);
    expect(onMic).not.toHaveBeenCalledWith(true);

    const b = pendingMic();
    const c = pendingMic();
    capture.setTrackEnabled(true);
    capture.setTrackEnabled(false);
    capture.setTrackEnabled(true);
    c.grant();
    b.grant();
    await settle();
    expect(b.track.stopped).toBe(true);
    expect(c.track.stopped).toBe(false);
    expect(ctx.createMediaStreamSource).toHaveBeenCalledTimes(2);
    expect(onMic.mock.calls.filter(([live]) => live === true)).toHaveLength(1);
    capture.close();
    expect(c.track.stopped).toBe(true);
  });

  it("on a computer the track is only muted and the audio session is left alone", async () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (X11; Linux x86_64) Chrome/120");
    const h = await thinking();
    expect(stubs.tracks[0]).toMatchObject({ enabled: false, stopped: false });
    expect(stubs.audioSession.type).toBe("auto");
    await interrupt(h);
    expect(stubs.tracks[0]?.enabled).toBe(true);
    expect(stubs.getUserMedia).toHaveBeenCalledTimes(1);
  });
});
