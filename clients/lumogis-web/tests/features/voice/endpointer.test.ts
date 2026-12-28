// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { describe, expect, it } from "vitest";

import { createEndpointer, END_MS, MAX_UTTERANCE_MS, type EndpointEvent } from "@/features/voice/endpointer";

import { FRAME, LOUD, QUIET, RATE, feed, frame } from "./frames";

const types = (evs: EndpointEvent[]) => evs.map((e) => e.type);
const ends = (evs: EndpointEvent[]) => evs.filter((e) => e.type === "speech-end");

describe("endpointer", () => {
  it("stays silent on silence", () => {
    const ep = createEndpointer();
    expect(feed(ep, QUIET, 3000)).toEqual([]);
  });

  it("starts after 200 ms of loud and ends after 900 ms of quiet, pre-roll included", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    const evs = [...feed(ep, LOUD, 1000), ...feed(ep, QUIET, 1000)];
    expect(types(evs)).toEqual(["speech-start", "speech-end"]);
    const end = ends(evs)[0] as Extract<EndpointEvent, { type: "speech-end" }>;
    expect(end.reason).toBe("silence");
    // 300 ms pre-roll + 1000 ms speech + 900 ms of quiet
    expect(end.samples.length / RATE).toBeGreaterThanOrEqual(0.3 + 1.0);
    expect(end.voicedMs).toBeGreaterThanOrEqual(900);
  });

  it("drops an utterance shorter than 350 ms: no speech-end, one speech-dropped", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    const evs = [...feed(ep, LOUD, 300), ...feed(ep, QUIET, 1200)];
    // VERIFY-PLAN: a dropped utterance now says so, so the loop can clear its "heard you" ring
    expect(types(evs)).toEqual(["speech-start", "speech-dropped"]);
    // and the detector is waiting again
    expect(types(feed(ep, LOUD, 600).concat(feed(ep, QUIET, 1200)))).toEqual(["speech-start", "speech-end"]);
  });

  it("keeps an utterance of 360 ms and drops one of 340 ms (the pre-roll does not count)", () => {
    const keep = createEndpointer();
    feed(keep, QUIET, 1000);
    expect(ends([...feed(keep, LOUD, 360), ...feed(keep, QUIET, 1200)])).toHaveLength(1);
    const drop = createEndpointer();
    feed(drop, QUIET, 1000);
    expect(ends([...feed(drop, LOUD, 340), ...feed(drop, QUIET, 1200)])).toHaveLength(0);
  });

  it("holds one utterance through a 400 ms pause", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    const evs = [
      ...feed(ep, LOUD, 800),
      ...feed(ep, QUIET, 400),
      ...feed(ep, LOUD, 800),
      ...feed(ep, QUIET, 1200),
    ];
    expect(types(evs)).toEqual(["speech-start", "speech-end"]);
  });

  it("ends a runaway utterance at 60 s with reason max", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    const evs = feed(ep, LOUD, MAX_UTTERANCE_MS + 2000);
    expect(ends(evs)[0]).toMatchObject({ reason: "max" });
  });

  it("adapts its floor to steady noise: a level that would start speech at first no longer does", () => {
    const fresh = createEndpointer();
    feed(fresh, QUIET, 1000);
    expect(types(feed(fresh, QUIET * 5, 400))).toEqual(["speech-start"]);
    const adapted = createEndpointer();
    feed(adapted, QUIET, 1000);
    feed(adapted, QUIET * 2.5, 8000); // below the start ratio: the floor follows it up
    expect(feed(adapted, QUIET * 5, 400)).toEqual([]);
  });

  it("in speaking mode needs 300 ms above 5× the floor to barge in, and hands the utterance over", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    ep.setMode("speaking");
    expect(feed(ep, QUIET * 4, 600)).toEqual([]); // 4× is not enough
    expect(feed(ep, QUIET * 6, 240)).toEqual([]); // 240 ms is not enough
    expect(types(feed(ep, QUIET * 6, 200))).toEqual(["barge-in"]);
    ep.setMode("listening"); // the loop's call: a no-op that keeps the utterance
    const evs = [...feed(ep, QUIET * 6, 400), ...feed(ep, QUIET, 1200)];
    expect(types(evs)).toEqual(["speech-end"]);
    const end = evs[0] as Extract<EndpointEvent, { type: "speech-end" }>;
    // starts with the barge-in run, so it is longer than the 400 ms spoken afterwards
    expect(end.samples.length / RATE).toBeGreaterThan(0.9);
  });

  it("paused mode ignores loud frames and leaves the floor alone", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    ep.setMode("paused");
    expect(feed(ep, LOUD, 2000)).toEqual([]);
    ep.setMode("listening");
    // the floor did not rise: 5× the original quiet still starts speech
    expect(types(feed(ep, QUIET * 5, 400))).toEqual(["speech-start"]);
  });

  it("speaking mode freezes the floor: steady playback-level frames do not dull barge-in", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    ep.setMode("speaking");
    feed(ep, QUIET * 4, 5000); // playback residue, below the barge ratio
    expect(types(feed(ep, QUIET * 6, 400))).toEqual(["barge-in"]);
  });

  it("gives the same events whether frames arrive spaced or in one burst (audio-time clock)", () => {
    const script: number[] = [
      ...Array(50).fill(QUIET),
      ...Array(50).fill(LOUD),
      ...Array(60).fill(QUIET),
    ];
    const spaced = createEndpointer();
    const burst = createEndpointer();
    const a: EndpointEvent[] = [];
    const b: EndpointEvent[] = [];
    for (const r of script) {
      const ev = spaced.push(frame(r));
      if (ev) a.push(ev);
    }
    // a stall, then everything at once: same frames, no clock input
    for (const r of script) {
      const ev = burst.push(frame(r));
      if (ev) b.push(ev);
    }
    expect(types(a)).toEqual(types(b));
    expect(types(a)).toEqual(["speech-start", "speech-end"]);
    expect(END_MS).toBe(900);
  });

  it("counts a frame's length, not how often frames arrive", () => {
    const ep = createEndpointer();
    feed(ep, QUIET, 1000);
    // five 80 ms frames are 400 ms of loud, however fast they arrive
    const big = { rms: LOUD, samples: new Float32Array(FRAME * 4).fill(LOUD), sampleRate: RATE };
    const evs: EndpointEvent[] = [];
    for (let i = 0; i < 5; i += 1) {
      const ev = ep.push(big);
      if (ev) evs.push(ev);
    }
    expect(types(evs)).toEqual(["speech-start"]);
  });
});
