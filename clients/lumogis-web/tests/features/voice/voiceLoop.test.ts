// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MIC_REFUSED_MSG } from "@/hooks/useAudioRecorder";
import { VOICE_MIC_PAUSED, VOICE_RUNAWAY, VOICE_TAP_NOTICE } from "@/copy/voice";
import { VoiceUnavailableError } from "@/features/voice/voiceLoop";
import { HANDOVER_DEAF_MS } from "@/features/voice/voicePlatform";

import { ApiError, LOUD, QUIET, makeRig, type Rig } from "./voiceLoopRig";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

const state = (r: Rig) => r.loop.getSnapshot().state;

/** Open, say a question, and let the transcript through: the loop is "thinking". */
async function toThinking(r: Rig, text = "What's in the freezer list?"): Promise<void> {
  await r.open();
  r.say();
  expect(state(r)).toBe("transcribing");
  r.transcribes[0]?.resolve(text);
  await r.flush();
}

describe("VoiceLoop — the happy path", () => {
  it("opens, hears a question, sends it, speaks the answer and listens again", async () => {
    const r = makeRig();
    await r.open();
    expect(state(r)).toBe("listening");
    r.say();
    expect(state(r)).toBe("transcribing");
    r.transcribes[0]?.resolve("What's in the freezer list?");
    await r.flush();
    expect(state(r)).toBe("thinking");
    expect(r.sends).toHaveLength(1);
    expect(r.sends[0]).toMatchObject({ text: "What's in the freezer list?", afterStop: false });

    const sink = r.sends[0]!.sink;
    sink.onDelta("The freezer list has peas and bread. ");
    sink.onDelta("Anything else?");
    expect(r.queueLog).toEqual(["enqueue:The freezer list has peas and bread."]);
    r.queue.playing();
    expect(state(r)).toBe("speaking");
    sink.onEnd("complete");
    expect(r.queueLog.at(-2)).toBe("enqueue:Anything else?");
    expect(r.queueLog.at(-1)).toBe("end");
    r.queue.idle();
    expect(state(r)).toBe("listening");
    expect(r.loop.getSnapshot().answerText).toContain("peas and bread");
  });

  it("drops an empty transcript without sending", async () => {
    const r = makeRig();
    await r.open();
    r.say();
    r.transcribes[0]?.resolve("  ");
    await r.flush();
    expect(state(r)).toBe("listening");
    expect(r.sends).toHaveLength(0);
  });

  it("shows the recorder's refusal line when the microphone is refused", async () => {
    const r = makeRig({ openFails: new Error("NotAllowedError") });
    await r.open();
    expect(r.loop.getSnapshot()).toMatchObject({ state: "error", error: MIC_REFUSED_MSG, fatal: true });
  });

  it("shows a capture's own reason (the worklet did not load)", async () => {
    const r = makeRig({ openFails: new VoiceUnavailableError("Talk is not available in this browser.") });
    await r.open();
    expect(r.loop.getSnapshot().error).toBe("Talk is not available in this browser.");
  });

  it("shows the words for a missing speech model and offers Try again", async () => {
    const r = makeRig();
    await r.open();
    r.say();
    r.transcribes[0]?.reject(new ApiError(503, "x", "stt_model_missing"));
    await r.flush();
    expect(state(r)).toBe("error");
    expect(r.loop.getSnapshot().error).toMatch(/still downloading/);
    r.loop.tryAgain();
    expect(state(r)).toBe("listening");
  });

  it("shows the page's copy for a send that failed, and listens again", async () => {
    const r = makeRig();
    await toThinking(r);
    r.sends[0]!.sink.onEnd("error", "You're offline.");
    r.queue.idle();
    expect(state(r)).toBe("listening");
    expect(r.loop.getSnapshot().notice).toBe("You're offline.");
    expect(r.queueLog).not.toContain("enqueue:You're offline.");
  });

  it("lets queued audio play out when the answer ends in an error while speaking", async () => {
    const r = makeRig();
    await toThinking(r);
    const sink = r.sends[0]!.sink;
    sink.onDelta("Here is the first part of it. ");
    r.queue.playing();
    sink.onEnd("error", "The answer stopped.");
    expect(state(r)).toBe("speaking");
    r.queue.idle();
    expect(state(r)).toBe("listening");
    expect(r.loop.getSnapshot().notice).toBe("The answer stopped.");
  });
});

describe("VoiceLoop — interrupt and close", () => {
  it("tap while thinking stops the answer once and listens", async () => {
    const r = makeRig();
    await toThinking(r);
    const sink = r.sends[0]!.sink;
    r.loop.interrupt();
    expect(r.stopAnswer).toHaveBeenCalledTimes(1);
    expect(sink.signal.aborted).toBe(true);
    expect(r.queueLog).toContain("cancel");
    expect(state(r)).toBe("listening");
  });

  it("close() never stops the answer, releases the mic and ends in off", async () => {
    const r = makeRig();
    await toThinking(r);
    const sink = r.sends[0]!.sink;
    r.loop.close();
    expect(r.stopAnswer).not.toHaveBeenCalled();
    expect(r.capture.closed).toBe(1);
    expect(state(r)).toBe("off");
    sink.onDelta("late words. ");
    expect(r.queueLog.filter((l) => l.startsWith("enqueue"))).toEqual([]);
  });

  it("tap while transcribing aborts the request and drops the late transcript", async () => {
    const r = makeRig();
    await r.open();
    r.say();
    r.loop.interrupt();
    expect(r.transcribes[0]?.signal.aborted).toBe(true);
    expect(state(r)).toBe("listening");
    r.transcribes[0]?.resolve("too late");
    await r.flush();
    expect(r.sends).toHaveLength(0);
  });

  it("waits for the interrupted turn's end before sending the next question, then says afterStop", async () => {
    const r = makeRig();
    await toThinking(r);
    const first = r.sends[0]!.sink;
    r.loop.interrupt();
    r.say(); // the next question, spoken at once
    r.transcribes.at(-1)?.resolve("And the fridge?");
    await r.flush();
    expect(state(r)).toBe("thinking");
    expect(r.sends).toHaveLength(1); // not sent yet: the old turn has not ended
    first.onDelta("a late delta from the stopped answer. ");
    expect(r.queueLog.filter((l) => l.startsWith("enqueue"))).toEqual([]);
    expect(r.loop.getSnapshot().answerText).toBe("");
    first.onEnd("stopped");
    expect(r.sends).toHaveLength(2);
    expect(r.sends[1]).toMatchObject({ text: "And the fridge?", afterStop: true });
  });

  it("ignores a late onEnd from a closed session", async () => {
    const r = makeRig();
    await toThinking(r);
    const sink = r.sends[0]!.sink;
    r.loop.close();
    await r.open();
    sink.onEnd("complete");
    expect(state(r)).toBe("listening");
    expect(r.queueLog.at(-1)).not.toBe("end");
  });

  it("closes with the paused-microphone line when the track ends", async () => {
    const r = makeRig();
    await r.open();
    r.capture.end();
    expect(r.loop.getSnapshot()).toMatchObject({ state: "error", error: VOICE_MIC_PAUSED, fatal: true });
    expect(r.capture.closed).toBe(1);
  });
});

describe("VoiceLoop — the microphone while Lumogis answers", () => {
  it("under tap the mic track is off while thinking and speaking; under speech it stays on", async () => {
    const tap = makeRig({ bargeIn: "tap" });
    await toThinking(tap);
    expect(tap.capture.tracks.at(-1)).toBe(false);
    tap.sends[0]!.sink.onDelta("An answer in one sentence. ");
    tap.queue.playing();
    expect(tap.capture.tracks.at(-1)).toBe(false);
    const speech = makeRig({ bargeIn: "speech" });
    await toThinking(speech);
    expect(speech.capture.tracks.at(-1)).toBe(true);
  });
});

describe("VoiceLoop — a capture that releases the microphone", () => {
  const snap = (r: Rig) => r.loop.getSnapshot();

  /** Thinking with the microphone closed, then the answer spoken to its end. */
  async function handedOver(r: Rig): Promise<void> {
    await toThinking(r);
    expect(r.capture.tracks.at(-1)).toBe(false);
    r.capture.mic(false);
    const sink = r.sends[0]!.sink;
    sink.onDelta("The freezer list has peas and bread. ");
    r.queue.playing();
    sink.onEnd("complete");
    r.queue.idle();
  }

  it("asks for it back at the hand-over, at once, while the endpointer is still deaf", async () => {
    const r = makeRig({ releasesMic: true });
    await handedOver(r);
    expect(r.capture.tracks.at(-1)).toBe(true);
    r.capture.mic(true);
    r.frames(LOUD, 500);
    r.frames(QUIET, 1500);
    expect(r.transcribes).toHaveLength(1);
  });

  it.each([100, 900])("is not ready before both the microphone (%i ms) and the window", async (ms) => {
    const r = makeRig({ releasesMic: true });
    await handedOver(r);
    const seen: boolean[] = [];
    r.loop.subscribe(() => seen.push(snap(r).micReady));
    vi.advanceTimersByTime(ms);
    r.capture.mic(true);
    expect(snap(r).micReady).toBe(ms >= HANDOVER_DEAF_MS);
    vi.advanceTimersByTime(Math.max(0, HANDOVER_DEAF_MS - ms));
    expect(snap(r).micReady).toBe(true);
    expect(seen.at(-1)).toBe(true); // the end of the window is announced
  });

  it("follows onMic, ignores a closed session's, and counts no dropped frames across a reopen", async () => {
    const r = makeRig({ releasesMic: true });
    await r.open();
    expect(snap(r).micReady).toBe(true);
    r.frames(QUIET, 100);
    r.capture.mic(false);
    expect(snap(r).micReady).toBe(false);
    r.gap();
    r.capture.mic(true);
    r.frames(QUIET, 100);
    expect(snap(r)).toMatchObject({ micReady: true, debug: { droppedFrames: 0 } });
    r.loop.close();
    await r.open();
    r.capture.opened[0]!.onMic(false);
    expect(snap(r).micReady).toBe(true);
  });
});

describe("VoiceLoop — barge-in by speech", () => {
  it("interrupts when the member talks over the answer, and keeps what they said as the next question", async () => {
    const r = makeRig({ bargeIn: "speech" });
    await toThinking(r);
    const sink = r.sends[0]!.sink;
    sink.onDelta("The freezer list has peas and bread. ");
    r.queue.playing();
    expect(state(r)).toBe("speaking");
    r.frames(LOUD, 400); // talking over it
    expect(r.stopAnswer).toHaveBeenCalledTimes(1);
    expect(state(r)).toBe("listening");
    r.frames(QUIET, 1000);
    expect(state(r)).toBe("transcribing");
    r.transcribes.at(-1)?.resolve("No, what about the fridge");
    await r.flush();
    expect(r.sends).toHaveLength(1); // waits for the stopped turn's end
    sink.onEnd("stopped");
    expect(r.sends[1]).toMatchObject({ text: "No, what about the fridge", afterStop: true });
  });

  it("drops an utterance that repeats Lumogis (an echo); the second echo switches the session to tap", async () => {
    const r = makeRig({ bargeIn: "speech" });
    await toThinking(r);
    let sink = r.sends[0]!.sink;
    for (let echo = 1; echo <= 2; echo += 1) {
      sink.onDelta("The freezer list has peas and bread. ");
      r.queue.playing();
      r.frames(LOUD, 400); // "talking over it": it is Lumogis's own voice
      r.frames(QUIET, 1000);
      r.transcribes.at(-1)?.resolve("the freezer list has peas and bread");
      await r.flush();
      expect(state(r)).toBe("listening");
      expect(r.sends).toHaveLength(echo); // the echo was not sent
      expect(r.loop.getSnapshot().bargeIn).toBe(echo === 2 ? "tap" : "speech");
      sink.onEnd("stopped"); // the interrupted answer reports its end
      if (echo === 1) {
        // a real question follows, and a new answer starts
        r.say(800);
        r.transcribes.at(-1)?.resolve("what else is on the list");
        await r.flush();
        sink = r.sends.at(-1)!.sink;
      }
    }
    expect(r.loop.getSnapshot().notice).toBe(VOICE_TAP_NOTICE);
  });
});

describe("VoiceLoop — a sound too short to be a question", () => {
  it("a cough that stops the answer clears the ring and the barge-in mark; the next question is not judged as a barge-in", async () => {
    const r = makeRig({ bargeIn: "speech" });
    await toThinking(r);
    const sink = r.sends[0]!.sink;
    sink.onDelta("The freezer list has peas and bread. ");
    r.queue.playing();
    r.frames(LOUD, 320); // passes BARGE_MS (300 ms), not MIN_UTTERANCE_MS (350 ms)
    expect(r.stopAnswer).toHaveBeenCalledTimes(1);
    r.frames(QUIET, 1000);
    expect(state(r)).toBe("listening");
    expect(r.loop.getSnapshot().heard).toBe(false);
    expect(r.transcribes).toHaveLength(1); // only the first question was transcribed
    sink.onEnd("stopped");
    // well after playback: an ordinary question, not an echo candidate
    r.frames(QUIET, 4000);
    r.say(800);
    r.transcribes.at(-1)?.resolve("The freezer list has peas and bread please");
    await r.flush();
    expect(r.sends).toHaveLength(2);
  });
});

describe("VoiceLoop — runaway under speech barge-in", () => {
  it("six quick barge-ins in a row close it, even though each barge-in's utterance is judged too", async () => {
    const r = makeRig({ bargeIn: "speech" });
    await toThinking(r);
    let sink = r.sends[0]!.sink;
    for (let i = 1; i <= 6; i += 1) {
      sink.onDelta(`Answer number ${i} is here for you. `);
      r.queue.playing();
      r.frames(LOUD, 400); // a barge-in within 1.5 s of the first sound
      if (state(r) === "error") break;
      r.frames(QUIET, 1000);
      r.transcribes.at(-1)?.resolve(`something else entirely number ${i}`);
      await r.flush();
      sink.onEnd("stopped");
      sink = r.sends.at(-1)!.sink;
    }
    expect(r.loop.getSnapshot()).toMatchObject({ state: "error", error: VOICE_RUNAWAY, fatal: true });
  });
});

describe("VoiceLoop — the hand-over under tap", () => {
  async function answered(r: Rig, sentence = "The freezer list has peas and bread. ") {
    await toThinking(r);
    const sink = r.sends[0]!.sink;
    sink.onDelta(sentence);
    r.queue.playing();
    sink.onEnd("complete");
    r.queue.idle();
    return sink;
  }

  it("is deaf for HANDOVER_DEAF_MS after Lumogis stops speaking, and the mic track is off", async () => {
    const r = makeRig();
    await answered(r);
    expect(state(r)).toBe("listening");
    expect(r.capture.tracks.at(-1)).toBe(false);
    r.frames(LOUD, 500); // the room's tail, inside the deaf window
    r.frames(QUIET, 1500); // long enough for any utterance to end and be transcribed
    expect(r.transcribes).toHaveLength(1); // only the first question was ever transcribed
    expect(state(r)).toBe("listening");
    expect(r.capture.tracks.at(-1)).toBe(true); // the window is over: the mic is back
  });

  it("drops a near-playback utterance that repeats the last sentence, and sends one that does not", async () => {
    const r = makeRig();
    await answered(r);
    vi.advanceTimersByTime(700);
    r.frames(LOUD, 800);
    r.frames(QUIET, 1000);
    r.transcribes.at(-1)?.resolve("the freezer list has peas and bread");
    await r.flush();
    expect(r.sends).toHaveLength(1); // echo: not sent
    expect(state(r)).toBe("listening");
    r.frames(LOUD, 800);
    r.frames(QUIET, 1000);
    r.transcribes.at(-1)?.resolve("add milk to the shopping list please");
    await r.flush();
    expect(r.sends).toHaveLength(2);
  });

  it("ends a runaway of six turns in a row sent right after Lumogis's own voice", async () => {
    const r = makeRig();
    await toThinking(r);
    let sink = r.sends[0]!.sink;
    for (let turn = 1; turn <= 6; turn += 1) {
      sink.onDelta(`Answer number ${turn} is here for you. `);
      r.queue.playing();
      sink.onEnd("complete");
      r.queue.idle();
      if (state(r) === "error") break;
      vi.advanceTimersByTime(HANDOVER_DEAF_MS + 50);
      r.frames(LOUD, 800);
      r.frames(QUIET, 1000);
      r.transcribes.at(-1)?.resolve(`a different question number ${turn}`);
      await r.flush();
      if (state(r) === "error") break;
      sink = r.sends.at(-1)!.sink;
    }
    expect(r.loop.getSnapshot()).toMatchObject({ state: "error", error: VOICE_RUNAWAY, fatal: true });
  });
});

describe("VoiceLoop — level", () => {
  it("publishes at most every 66 ms and only on a change of 0.02 or more", async () => {
    const r = makeRig();
    await r.open();
    const seen: number[] = [];
    r.loop.subscribe(() => seen.push(r.loop.getSnapshot().level));
    r.frames(0.05, 20);
    r.frames(0.05, 20); // too soon, and no change
    r.frames(0.0501, 100); // no change
    r.frames(0.09, 100); // a real change
    expect(seen.length).toBeGreaterThan(0);
    expect(seen.length).toBeLessThan(6);
    expect(new Set(seen).size).toBe(seen.length);
  });
});

describe("VoiceLoop — the pieces of an answer", () => {
  const first = "Here is how it is done. ";
  const later = "Then the dough rests, rises and doubles for about an hour in a warm place.";

  it.each([
    ["home", ["enqueue:Then the dough rests,", "enqueue:rises and doubles for about an hour in a warm place."]],
    ["device", [`enqueue:${later}`]],
  ] as const)("cuts later sentences only for the household's voice: %s", async (mode, rest) => {
    const r = makeRig();
    Object.assign(r.queue, { mode });
    await toThinking(r);
    r.sends[0]!.sink.onDelta(first);
    r.sends[0]!.sink.onDelta(later);
    r.sends[0]!.sink.onEnd("complete");
    expect(r.queueLog).toEqual(["enqueue:Here is how it is done.", ...rest, "end"]);
  });
});
