// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Synthetic 20 ms frames at 16 kHz (320 samples) for the endpointer and loop tests.
import type { EndpointEvent, EndpointFrame, Endpointer } from "@/features/voice/endpointer";

export const RATE = 16000;
export const FRAME = 320; // 20 ms

export function frame(rms: number): EndpointFrame {
  return { rms, samples: new Float32Array(FRAME).fill(rms), sampleRate: RATE };
}

/** Push `ms` of constant level; returns the events seen (in order). */
export function feed(ep: Endpointer, rms: number, ms: number): EndpointEvent[] {
  const out: EndpointEvent[] = [];
  for (let t = 0; t < ms; t += 20) {
    const ev = ep.push(frame(rms));
    if (ev) out.push(ev);
  }
  return out;
}

export const QUIET = 0.01;
export const LOUD = 0.2; // 20× the floor
